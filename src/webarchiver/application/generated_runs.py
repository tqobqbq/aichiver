from __future__ import annotations

import hashlib
import json
import math
import secrets
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    CrawlerScript,
    GeneratedAiBudgetApproval,
    GeneratedAiCallQuotaLedger,
    GeneratedAiProviderBillingReconciliation,
    GeneratedAiProviderPriceVersion,
    GeneratedCrawlerAutomationRequest,
    GeneratedLearningSampleLabel,
    GeneratedLearningSnapshotExportResult,
    GeneratedLearningSnapshotExportWorkItem,
    GeneratedLearningSnapshotManifest,
    GeneratedPromptModelOfflineReplayResult,
    GeneratedPromptModelOfflineReplayWorkItem,
    GeneratedPromptModelRolloutDecision,
    GeneratedScriptRunBenchmark,
    GeneratedScriptRunPrompt,
    GeneratedScriptRun,
)
from webarchiver.extract.schemas import ExtractionSchema
from webarchiver.storage.factory import build_artifact_storage


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)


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
PROMOTION_READINESS_PROFILE = "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1"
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
AI_CALL_TOKEN_QUOTA_ENFORCEMENT_PROFILE = (
    "openai-responses-generated-ai-call-token-quota-enforcement-v1"
)
AI_BUDGET_APPROVAL_ENFORCEMENT_PROFILE = (
    "openai-responses-generated-ai-budget-approval-enforcement-v1"
)
AI_PROVIDER_PRICE_VERSION_RECORD_PROFILE = "openai-responses-generated-ai-provider-price-version-record-v1"
AI_PROVIDER_PRICE_TABLE_PROFILE = "openai-responses-generated-ai-provider-price-table-profile-v1"
AI_PROVIDER_BILLING_RECONCILIATION_RECORD_PROFILE = (
    "openai-responses-generated-ai-provider-billing-reconciliation-record-v1"
)
AI_BUDGET_APPROVAL_RECORD_PROFILE = "openai-responses-generated-ai-budget-approval-record-v1"
AI_BUDGET_APPROVAL_PROFILE = "openai-responses-generated-ai-budget-approval-profile-v1"
GENERATED_CRAWLER_DEPLOYMENT_PROFILE = "dagster-inspired-generated-crawler-deployment-profile-v1"
GENERATED_CRAWLER_AUTOMATION_PLAN_PROFILE = "dagster-inspired-generated-crawler-automation-plan-v1"
GENERATED_RECURRING_SCHEDULE_READINESS_PROFILE = (
    "dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_LEDGER_PROFILE = (
    "temporal-inspired-generated-crawler-automation-request-ledger-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_LIST_PROFILE = (
    "temporal-inspired-generated-crawler-automation-request-list-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_QUEUE_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_HEALTH_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_DEAD_LETTER_REVIEW_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_COMPLETION_OUTCOME_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_IMPROVEMENT_PRIORITY_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_REPAIR_ADVISORY_PREVIEW_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_BACKOFF_PROFILE = (
    "airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_REQUEUE_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_DEAD_LETTER_REQUEUE_PROFILE = (
    "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_REQUEUE_PROFILE = (
    "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_REQUEUE_READY_PROFILE = (
    "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_PROFILE = (
    "temporal-sqs-inspired-generated-crawler-automation-request-claim-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_NEXT_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_NEXT_PREVIEW_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_HEARTBEAT_PROFILE = (
    "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_RENEWAL_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_COMPLETION_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1"
)
GENERATED_CRAWLER_AUTOMATION_REQUEST_STALE_RECLAIM_PROFILE = (
    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1"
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
        run_id = int(getattr(run, "id", None) or run_id)
        _record_generated_run_benchmark_rows(db, run_id=run_id, evaluation=evaluation)
        _record_generated_run_prompt_rows(
            db,
            run_id=run_id,
            profile=profile,
            generation=generation,
            evaluation=evaluation,
            registration=registration,
            sample_summaries=sample_summaries,
        )
    return run


def _record_generated_run_benchmark_rows(db: Session, *, run_id: int, evaluation: dict) -> None:
    trial_results = evaluation.get("trial_results") if isinstance(evaluation, dict) else None
    if not isinstance(trial_results, list):
        return
    for index, item in enumerate(trial_results):
        if not isinstance(item, dict):
            continue
        result_payload = item.get("result") if isinstance(item.get("result"), dict) else item
        raw_error_kind = item.get("error_kind") or (result_payload.get("error_kind") if isinstance(result_payload, dict) else None)
        db.add(
            GeneratedScriptRunBenchmark(
                run_id=run_id,
                trial_index=index,
                url=_optional_str(item.get("url")),
                success=bool(item.get("success")),
                capture_id=_int_summary_value(item.get("capture_id") or result_payload.get("capture_id")),
                capture_kind=_optional_str(item.get("capture_kind") or result_payload.get("capture_kind")),
                error_kind=_runtime_failure_error_kind(raw_error_kind),
                error=_optional_str(item.get("error") or result_payload.get("error")),
                result_json=result_payload if isinstance(result_payload, dict) else item,
            )
        )


def _record_generated_run_prompt_rows(
    db: Session,
    *,
    run_id: int,
    profile: dict,
    generation: dict,
    evaluation: dict,
    registration: dict,
    sample_summaries: list[dict] | None,
) -> None:
    seen: set[tuple[str | None, str | None, str | None]] = set()
    for payload in (profile, generation, evaluation, registration):
        _maybe_add_generated_run_prompt_row(db, run_id=run_id, prompt=_prompt_payload(payload), seen=seen)
    for summary in sample_summaries or []:
        if isinstance(summary, dict):
            _maybe_add_generated_run_prompt_row(db, run_id=run_id, prompt=_prompt_payload(summary), seen=seen)


def _prompt_payload(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    prompt = payload.get("prompt")
    if isinstance(prompt, dict):
        return prompt
    if payload.get("prompt_key") or payload.get("prompt_version") or payload.get("instructions"):
        return payload
    return None


def _maybe_add_generated_run_prompt_row(
    db: Session,
    *,
    run_id: int,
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
    db.add(
        GeneratedScriptRunPrompt(
            run_id=run_id,
            stage=stage,
            prompt_key=prompt_key,
            prompt_version=prompt_version,
            schema_name=_optional_str(prompt.get("schema_name")),
            instructions=_optional_str(prompt.get("instructions")),
            response_schema_json=prompt.get("response_schema") if isinstance(prompt.get("response_schema"), dict) else None,
        )
    )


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


def record_generated_ai_call_quota_ledger_rows(
    db: Session,
    rows: list[GeneratedScriptRun],
    *,
    commit: bool = True,
) -> dict[str, object]:
    return _record_ai_call_quota_ledger(db, rows, commit=commit)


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
        "benchmarks": [_serialize_generated_script_run_benchmark(row) for row in benchmarks or []],
        "prompts": [_serialize_generated_script_run_prompt(row) for row in prompts or []],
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

    def validation_outcome_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_validation_outcome_scorecard(summaries), limit=limit, truncated=truncated)

    def saved_information_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_saved_information_scorecard(summaries), limit=limit, truncated=truncated)

    def usefulness_pressure_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_generated_usefulness_pressure_profile(summaries), limit=limit, truncated=truncated)

    def content_near_duplicate_signature_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _generated_content_near_duplicate_signature_profile(summaries),
            limit=limit,
            truncated=truncated,
        )

    def content_near_duplicate_index_feed_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _generated_content_near_duplicate_index_feed_readiness_profile(summaries),
            limit=limit,
            truncated=truncated,
        )

    def structured_metadata_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_structured_metadata_scorecard(summaries), limit=limit, truncated=truncated)

    def browser_escalation_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_browser_escalation_scorecard(summaries), limit=limit, truncated=truncated)

    def browser_trace_readiness_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_browser_trace_readiness_profile(summaries), limit=limit, truncated=truncated)

    def selector_drift_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_selector_drift_scorecard(summaries), limit=limit, truncated=truncated)

    def selector_robustness_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        return self._with_input_run_window(_selector_robustness_scorecard(rows), limit=limit, truncated=truncated)

    def ai_call_usage_scorecard(
        self,
        db: Session,
        *,
        limit: int = 20,
        token_budget: int | None = None,
        input_token_price_usd_per_million: float | None = None,
        output_token_price_usd_per_million: float | None = None,
    ) -> dict[str, object]:
        if isinstance(token_budget, bool) or (token_budget is not None and token_budget < 1):
            raise ValueError("token_budget must be a positive integer")
        if _invalid_non_negative_float(input_token_price_usd_per_million):
            raise ValueError("input_token_price_usd_per_million must be a non-negative number")
        if _invalid_non_negative_float(output_token_price_usd_per_million):
            raise ValueError("output_token_price_usd_per_million must be a non-negative number")
        rows, truncated = self._recent_runs(db, limit=limit)
        return self._with_input_run_window(
            _ai_call_usage_scorecard(
                rows,
                token_budget=token_budget,
                input_token_price_usd_per_million=input_token_price_usd_per_million,
                output_token_price_usd_per_million=output_token_price_usd_per_million,
            ),
            limit=limit,
            truncated=truncated,
        )

    def prompt_model_evaluation_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        return self._with_input_run_window(
            _prompt_model_evaluation_scorecard(rows),
            limit=limit,
            truncated=truncated,
        )

    def prompt_model_rollback_advisory_preview(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        return self._with_input_run_window(
            _prompt_model_rollback_advisory_preview(rows),
            limit=limit,
            truncated=truncated,
        )

    def record_prompt_model_rollout_decision(
        self,
        db: Session,
        *,
        prompt_key: str,
        prompt_version: str,
        prompt_schema_name: str,
        model: str,
        decision: str,
        provider: str | None = None,
        decision_status: str = "recorded",
        target_prompt_version: str | None = None,
        evidence_source: str = "operator_review",
        evidence_window_run_count: int = 0,
        benchmark_pass_rate: float | None = None,
        accepted_run_count: int = 0,
        needs_review_run_count: int = 0,
        rejected_run_count: int = 0,
        total_repair_attempt_count: int = 0,
        decision_reason: str | None = None,
        decided_by: str | None = None,
        source: str | None = None,
    ) -> dict[str, object]:
        return _record_prompt_model_rollout_decision(
            db,
            prompt_key=prompt_key,
            prompt_version=prompt_version,
            prompt_schema_name=prompt_schema_name,
            model=model,
            decision=decision,
            provider=provider,
            decision_status=decision_status,
            target_prompt_version=target_prompt_version,
            evidence_source=evidence_source,
            evidence_window_run_count=evidence_window_run_count,
            benchmark_pass_rate=benchmark_pass_rate,
            accepted_run_count=accepted_run_count,
            needs_review_run_count=needs_review_run_count,
            rejected_run_count=rejected_run_count,
            total_repair_attempt_count=total_repair_attempt_count,
            decision_reason=decision_reason,
            decided_by=decided_by,
            source=source,
        )

    def prompt_model_rollout_decision_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        prompt_key: str | None = None,
        model: str | None = None,
        decision_status: str | None = None,
    ) -> dict[str, object]:
        return _prompt_model_rollout_decision_profile(
            db,
            limit=limit,
            prompt_key=prompt_key,
            model=model,
            decision_status=decision_status,
        )

    def enqueue_prompt_model_offline_replay_work_items(
        self,
        db: Session,
        *,
        limit: int = 20,
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _enqueue_prompt_model_offline_replay_work_items(db, rows, summaries),
            limit=limit,
            truncated=truncated,
        )

    def prompt_model_offline_replay_work_item_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        replay_status: str | None = None,
        prompt_key: str | None = None,
        model: str | None = None,
    ) -> dict[str, object]:
        return _prompt_model_offline_replay_work_item_profile(
            db,
            limit=limit,
            replay_status=replay_status,
            prompt_key=prompt_key,
            model=model,
        )

    def claim_next_prompt_model_offline_replay_work_item(
        self,
        db: Session,
        *,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _claim_next_prompt_model_offline_replay_work_item(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            now=now,
        )

    def heartbeat_prompt_model_offline_replay_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        worker_stage: str = "claimed",
        progress_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _heartbeat_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=worker_stage,
            progress_summary=progress_summary,
            now=now,
        )

    def complete_prompt_model_offline_replay_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        completion_status: str,
        completion_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _complete_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            completion_status=completion_status,
            completion_summary=completion_summary,
            now=now,
        )

    def reclaim_expired_prompt_model_offline_replay_work_items(
        self,
        db: Session,
        *,
        limit: int = 20,
        max_attempt_count: int = 3,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _reclaim_expired_prompt_model_offline_replay_work_items(
            db,
            limit=limit,
            max_attempt_count=max_attempt_count,
            now=now,
        )

    def record_prompt_model_offline_replay_result(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        result_status: str,
        replayed_sample_count: int,
        passed_sample_count: int = 0,
        failed_sample_count: int = 0,
        error_count: int = 0,
        evidence_source: str = "offline_replay_worker",
        artifact_digest_prefix: str | None = None,
        result_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _record_prompt_model_offline_replay_result(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            result_status=result_status,
            replayed_sample_count=replayed_sample_count,
            passed_sample_count=passed_sample_count,
            failed_sample_count=failed_sample_count,
            error_count=error_count,
            evidence_source=evidence_source,
            artifact_digest_prefix=artifact_digest_prefix,
            result_summary=result_summary,
            now=now,
        )

    def process_claimed_prompt_model_offline_replay_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        complete: bool = True,
        min_pass_rate: float = 0.8,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _process_claimed_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            complete=complete,
            min_pass_rate=min_pass_rate,
            now=now,
        )

    def prompt_model_offline_replay_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        complete: bool = True,
        min_pass_rate: float = 0.8,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _prompt_model_offline_replay_worker_tick(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            complete=complete,
            min_pass_rate=min_pass_rate,
            now=now,
        )

    def prompt_model_offline_replay_result_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        result_status: str | None = None,
        prompt_key: str | None = None,
        model: str | None = None,
    ) -> dict[str, object]:
        return _prompt_model_offline_replay_result_profile(
            db,
            limit=limit,
            result_status=result_status,
            prompt_key=prompt_key,
            model=model,
        )

    def prompt_model_offline_replay_rollout_gate_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        prompt_key: str | None = None,
        model: str | None = None,
        min_result_count: int = 1,
        min_replayed_sample_count: int = 1,
        min_pass_rate: float = 0.8,
        max_error_rate: float = 0.05,
    ) -> dict[str, object]:
        return _prompt_model_offline_replay_rollout_gate_profile(
            db,
            limit=limit,
            prompt_key=prompt_key,
            model=model,
            min_result_count=min_result_count,
            min_replayed_sample_count=min_replayed_sample_count,
            min_pass_rate=min_pass_rate,
            max_error_rate=max_error_rate,
        )

    def prompt_model_offline_replay_rollout_decision_controller(
        self,
        db: Session,
        *,
        prompt_key: str,
        prompt_version: str,
        prompt_schema_name: str,
        model: str,
        apply: bool = False,
        decision: str = "promote",
        decided_by: str | None = None,
        limit: int = 20,
        min_result_count: int = 1,
        min_replayed_sample_count: int = 1,
        min_pass_rate: float = 0.8,
        max_error_rate: float = 0.05,
    ) -> dict[str, object]:
        return _prompt_model_offline_replay_rollout_decision_controller(
            db,
            prompt_key=prompt_key,
            prompt_version=prompt_version,
            prompt_schema_name=prompt_schema_name,
            model=model,
            apply=apply,
            decision=decision,
            decided_by=decided_by,
            limit=limit,
            min_result_count=min_result_count,
            min_replayed_sample_count=min_replayed_sample_count,
            min_pass_rate=min_pass_rate,
            max_error_rate=max_error_rate,
        )

    def prompt_model_offline_replay_execution_plan_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        replay_status: str | None = "pending",
        min_label_coverage_ratio: float = 0.8,
        min_holdout_sample_count: int = 1,
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        bounded_label_limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 20
        profile = _prompt_model_offline_replay_execution_plan_profile(
            db,
            summaries,
            limit=limit,
            replay_status=replay_status,
            label_limit=max(bounded_label_limit * 5, SCORECARD_PROFILE_ITEM_LIMIT),
            min_label_coverage_ratio=min_label_coverage_ratio,
            min_holdout_sample_count=min_holdout_sample_count,
        )
        return self._with_input_run_window(profile, limit=limit, truncated=truncated)

    def record_ai_call_quota_ledger(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        return self._with_input_run_window(
            _record_ai_call_quota_ledger(db, rows),
            limit=limit,
            truncated=truncated,
        )

    def enforce_ai_call_token_quota(
        self,
        db: Session,
        *,
        max_tokens: int,
        window_seconds: int,
        requested_tokens: int,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _enforce_ai_call_token_quota(
            db,
            max_tokens=max_tokens,
            window_seconds=window_seconds,
            requested_tokens=requested_tokens,
            now=now,
        )

    def enforce_ai_budget_approval(
        self,
        db: Session,
        *,
        budget_scope: str,
        requested_tokens: int = 0,
        requested_cost: float = 0.0,
        provider: str | None = None,
        model: str | None = None,
        provider_stage: str | None = None,
        now: datetime | None = None,
        lookback_seconds: int = 3600,
        approval_limit: int = 1000,
    ) -> dict[str, object]:
        return _enforce_ai_budget_approval(
            db,
            budget_scope=budget_scope,
            requested_tokens=requested_tokens,
            requested_cost=requested_cost,
            provider=provider,
            model=model,
            provider_stage=provider_stage,
            now=now,
            lookback_seconds=lookback_seconds,
            approval_limit=approval_limit,
        )

    def record_ai_provider_price_version(
        self,
        db: Session,
        *,
        provider: str,
        model: str,
        price_version: str,
        input_token_price_per_million: float,
        output_token_price_per_million: float,
        currency: str = "USD",
        effective_from: datetime | None = None,
        effective_to: datetime | None = None,
        source: str | None = None,
        status: str = "active",
    ) -> dict[str, object]:
        return _record_ai_provider_price_version(
            db,
            provider=provider,
            model=model,
            price_version=price_version,
            input_token_price_per_million=input_token_price_per_million,
            output_token_price_per_million=output_token_price_per_million,
            currency=currency,
            effective_from=effective_from,
            effective_to=effective_to,
            source=source,
            status=status,
        )

    def ai_provider_price_table_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        provider: str | None = None,
        model: str | None = None,
    ) -> dict[str, object]:
        return _ai_provider_price_table_profile(db, limit=limit, provider=provider, model=model)

    def record_ai_provider_billing_reconciliation(
        self,
        db: Session,
        *,
        provider: str,
        billing_period_start: datetime,
        billing_period_end: datetime,
        provider_billed_cost: float,
        currency: str = "USD",
        source: str | None = None,
        ledger_limit: int = 10_000,
        tolerance_cost: float = 0.01,
    ) -> dict[str, object]:
        return _record_ai_provider_billing_reconciliation(
            db,
            provider=provider,
            billing_period_start=billing_period_start,
            billing_period_end=billing_period_end,
            provider_billed_cost=provider_billed_cost,
            currency=currency,
            source=source,
            ledger_limit=ledger_limit,
            tolerance_cost=tolerance_cost,
        )

    def record_ai_budget_approval(
        self,
        db: Session,
        *,
        budget_scope: str,
        token_budget: int = 0,
        cost_budget: float = 0.0,
        provider: str | None = None,
        model: str | None = None,
        currency: str = "USD",
        budget_period_start: datetime | None = None,
        budget_period_end: datetime | None = None,
        approval_status: str = "approved",
        requested_by: str | None = None,
        approved_by: str | None = None,
        source: str | None = None,
    ) -> dict[str, object]:
        return _record_ai_budget_approval(
            db,
            budget_scope=budget_scope,
            token_budget=token_budget,
            cost_budget=cost_budget,
            provider=provider,
            model=model,
            currency=currency,
            budget_period_start=budget_period_start,
            budget_period_end=budget_period_end,
            approval_status=approval_status,
            requested_by=requested_by,
            approved_by=approved_by,
            source=source,
        )

    def ai_budget_approval_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        budget_scope: str | None = None,
        approval_status: str | None = None,
    ) -> dict[str, object]:
        return _ai_budget_approval_profile(
            db,
            limit=limit,
            budget_scope=budget_scope,
            approval_status=approval_status,
        )

    def repair_readiness_scorecard(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_repair_readiness_scorecard(summaries), limit=limit, truncated=truncated)

    def quality_improvement_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_quality_improvement_profile(summaries), limit=limit, truncated=truncated)

    def learning_backlog_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_learning_backlog_profile(summaries), limit=limit, truncated=truncated)

    def learning_export_readiness_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _generated_learning_export_readiness_profile(summaries),
            limit=limit,
            truncated=truncated,
        )

    def learning_sample_manifest_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _generated_learning_sample_manifest_profile(summaries),
            limit=limit,
            truncated=truncated,
        )

    def record_learning_sample_label(
        self,
        db: Session,
        *,
        sample_key_hash_prefix: str,
        evidence_schema_version: str,
        split: str,
        label_kind: str,
        label_value: str,
        source: str,
        script_id: int | None = None,
        run_id: int | None = None,
        label_status: str = "recorded",
        confidence_bucket: str | None = None,
        reviewer_id: str | None = None,
        label_metadata: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return _record_learning_sample_label(
            db,
            sample_key_hash_prefix=sample_key_hash_prefix,
            evidence_schema_version=evidence_schema_version,
            split=split,
            label_kind=label_kind,
            label_value=label_value,
            source=source,
            script_id=script_id,
            run_id=run_id,
            label_status=label_status,
            confidence_bucket=confidence_bucket,
            reviewer_id=reviewer_id,
            label_metadata=label_metadata,
        )

    def learning_sample_label_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        split: str | None = None,
        label_kind: str | None = None,
        label_status: str | None = None,
    ) -> dict[str, object]:
        return _learning_sample_label_profile(
            db,
            limit=limit,
            split=split,
            label_kind=label_kind,
            label_status=label_status,
        )

    def learning_holdout_label_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        min_label_coverage_ratio: float = 0.8,
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        bounded_label_limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 20
        profile = _learning_holdout_label_readiness_profile(
            db,
            summaries,
            label_limit=max(bounded_label_limit * 5, SCORECARD_PROFILE_ITEM_LIMIT),
            min_label_coverage_ratio=min_label_coverage_ratio,
        )
        return self._with_input_run_window(profile, limit=limit, truncated=truncated)

    def learning_label_studio_task_export_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        split: str | None = None,
        label_status: str | None = "recorded",
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        bounded_label_limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 20
        profile = _learning_label_studio_task_export_profile(
            db,
            summaries,
            label_limit=max(bounded_label_limit * 5, SCORECARD_PROFILE_ITEM_LIMIT),
            split=split,
            label_status=label_status,
        )
        return self._with_input_run_window(profile, limit=limit, truncated=truncated)

    def learning_holdout_dataset_package_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        min_label_coverage_ratio: float = 0.8,
    ) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        bounded_label_limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else 20
        profile = _learning_holdout_dataset_package_profile(
            db,
            summaries,
            label_limit=max(bounded_label_limit * 5, SCORECARD_PROFILE_ITEM_LIMIT),
            min_label_coverage_ratio=min_label_coverage_ratio,
        )
        return self._with_input_run_window(profile, limit=limit, truncated=truncated)

    def record_learning_snapshot_manifest(
        self,
        db: Session,
        *,
        snapshot_id: str,
        export_window: str,
        shard_id: int,
        evidence_schema_version: str,
        producer_version: str,
        manifest_digest_prefix: str,
        source_run_watermark: int = 0,
        source_label_watermark: int = 0,
        row_count: int = 0,
        training_row_count: int = 0,
        holdout_row_count: int = 0,
        labeled_holdout_row_count: int = 0,
        byte_count: int = 0,
        content_digest_prefix: str | None = None,
        input_profile_digest_prefix: str | None = None,
        manifest_status: str = "recorded",
        manifest_metadata: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return _record_learning_snapshot_manifest(
            db,
            snapshot_id=snapshot_id,
            export_window=export_window,
            shard_id=shard_id,
            evidence_schema_version=evidence_schema_version,
            producer_version=producer_version,
            manifest_digest_prefix=manifest_digest_prefix,
            source_run_watermark=source_run_watermark,
            source_label_watermark=source_label_watermark,
            row_count=row_count,
            training_row_count=training_row_count,
            holdout_row_count=holdout_row_count,
            labeled_holdout_row_count=labeled_holdout_row_count,
            byte_count=byte_count,
            content_digest_prefix=content_digest_prefix,
            input_profile_digest_prefix=input_profile_digest_prefix,
            manifest_status=manifest_status,
            manifest_metadata=manifest_metadata,
        )

    def learning_snapshot_manifest_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        manifest_status: str | None = None,
    ) -> dict[str, object]:
        return _learning_snapshot_manifest_profile(
            db,
            limit=limit,
            manifest_status=manifest_status,
        )

    def enqueue_learning_snapshot_export_work_items(
        self,
        db: Session,
        *,
        limit: int = 20,
        manifest_status: str = "recorded",
        export_kind: str = "compact_learning_rows",
    ) -> dict[str, object]:
        return _enqueue_learning_snapshot_export_work_items(
            db,
            limit=limit,
            manifest_status=manifest_status,
            export_kind=export_kind,
        )

    def learning_snapshot_export_work_item_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        export_status: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, object]:
        return _learning_snapshot_export_work_item_profile(
            db,
            limit=limit,
            export_status=export_status,
            snapshot_id=snapshot_id,
        )

    def claim_next_learning_snapshot_export_work_item(
        self,
        db: Session,
        *,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _claim_next_learning_snapshot_export_work_item(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            now=now,
        )

    def heartbeat_learning_snapshot_export_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        worker_stage: str = "exporting",
        progress_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return _heartbeat_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=worker_stage,
            progress_summary=progress_summary,
        )

    def complete_learning_snapshot_export_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        completion_status: str,
        completion_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        return _complete_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            completion_status=completion_status,
            completion_summary=completion_summary,
        )

    def reclaim_expired_learning_snapshot_export_work_items(
        self,
        db: Session,
        *,
        limit: int = 20,
        max_attempt_count: int = 3,
    ) -> dict[str, object]:
        return _reclaim_expired_learning_snapshot_export_work_items(
            db,
            limit=limit,
            max_attempt_count=max_attempt_count,
        )

    def process_claimed_learning_snapshot_export_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        complete: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _process_claimed_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            complete=complete,
            now=now,
        )

    def learning_snapshot_export_result_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        result_status: str | None = None,
        snapshot_id: str | None = None,
    ) -> dict[str, object]:
        return _learning_snapshot_export_result_profile(
            db,
            limit=limit,
            result_status=result_status,
            snapshot_id=snapshot_id,
        )

    def learning_snapshot_export_artifact_fixity_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        result_status: str | None = None,
        snapshot_id: str | None = None,
        max_artifact_bytes: int = 1_048_576,
    ) -> dict[str, object]:
        return _learning_snapshot_export_artifact_fixity_profile(
            db,
            limit=limit,
            result_status=result_status,
            snapshot_id=snapshot_id,
            max_artifact_bytes=max_artifact_bytes,
        )

    def record_learning_snapshot_export_artifact_fixity(
        self,
        db: Session,
        *,
        limit: int = 20,
        result_status: str | None = None,
        snapshot_id: str | None = None,
        max_artifact_bytes: int = 1_048_576,
    ) -> dict[str, object]:
        return _record_learning_snapshot_export_artifact_fixity(
            db,
            limit=limit,
            result_status=result_status,
            snapshot_id=snapshot_id,
            max_artifact_bytes=max_artifact_bytes,
        )

    def learning_snapshot_export_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        complete: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return _learning_snapshot_export_worker_tick(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            complete=complete,
            now=now,
        )

    def monitoring_change_evidence_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(
            _monitoring_change_evidence_profile(summaries),
            limit=limit,
            truncated=truncated,
        )

    def learning_export_capacity_plan(
        self,
        *,
        expected_run_count: int = 100_000_000,
        average_compact_row_bytes: int = 768,
        learning_backlog_candidate_rate: float = 0.08,
        validation_holdout_fraction: float = 0.2,
        retained_export_window_count: int = 6,
        shard_count: int = 2048,
    ) -> dict[str, object]:
        return _generated_learning_export_capacity_plan(
            expected_run_count=expected_run_count,
            average_compact_row_bytes=average_compact_row_bytes,
            learning_backlog_candidate_rate=learning_backlog_candidate_rate,
            validation_holdout_fraction=validation_holdout_fraction,
            retained_export_window_count=retained_export_window_count,
            shard_count=shard_count,
        )

    def learning_snapshot_manifest_plan(
        self,
        *,
        expected_export_row_count: int = 48_000_000,
        average_manifest_entry_bytes: int = 256,
        export_window_count: int = 6,
        shard_count: int = 2048,
        checkpoint_interval_windows: int = 2,
    ) -> dict[str, object]:
        return _generated_learning_snapshot_manifest_plan(
            expected_export_row_count=expected_export_row_count,
            average_manifest_entry_bytes=average_manifest_entry_bytes,
            export_window_count=export_window_count,
            shard_count=shard_count,
            checkpoint_interval_windows=checkpoint_interval_windows,
        )

    def saved_field_coverage_plan(
        self,
        *,
        expected_run_count: int = 100_000_000,
        average_declared_field_count: int = 12,
        observed_field_coverage_rate: float = 0.65,
        average_field_evidence_row_bytes: int = 96,
        retained_evidence_window_count: int = 8,
        shard_count: int = 2048,
    ) -> dict[str, object]:
        return _generated_saved_field_coverage_plan(
            expected_run_count=expected_run_count,
            average_declared_field_count=average_declared_field_count,
            observed_field_coverage_rate=observed_field_coverage_rate,
            average_field_evidence_row_bytes=average_field_evidence_row_bytes,
            retained_evidence_window_count=retained_evidence_window_count,
            shard_count=shard_count,
        )

    def content_near_duplicate_index_plan(
        self,
        *,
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
        return _generated_content_near_duplicate_index_plan(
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

    def saved_information_yield_plan(
        self,
        *,
        expected_capture_count: int = 100_000_000_000,
        baseline_extracted_bytes_per_capture: int = 3_072,
        ai_extracted_bytes_per_capture: int = 512,
        ai_script_coverage_rate: float = 0.6,
        expected_script_count: int = 10_000,
        per_script_template_signature_bytes: int = 2_048,
        saved_record_index_row_bytes: int = 96,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        return _generated_saved_information_yield_plan(
            expected_capture_count=expected_capture_count,
            baseline_extracted_bytes_per_capture=baseline_extracted_bytes_per_capture,
            ai_extracted_bytes_per_capture=ai_extracted_bytes_per_capture,
            ai_script_coverage_rate=ai_script_coverage_rate,
            expected_script_count=expected_script_count,
            per_script_template_signature_bytes=per_script_template_signature_bytes,
            saved_record_index_row_bytes=saved_record_index_row_bytes,
            shard_count=shard_count,
        )

    def extraction_schema_migration_plan(
        self,
        *,
        expected_script_count: int = 10_000,
        average_schema_versions_per_script: int = 3,
        saved_records_per_script_version: int = 1_000_000,
        baseline_re_extraction_bytes_per_record: int = 1_024,
        schema_lineage_row_bytes: int = 192,
        migrated_records_rate: float = 0.6,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        return _generated_extraction_schema_migration_plan(
            expected_script_count=expected_script_count,
            average_schema_versions_per_script=average_schema_versions_per_script,
            saved_records_per_script_version=saved_records_per_script_version,
            baseline_re_extraction_bytes_per_record=baseline_re_extraction_bytes_per_record,
            schema_lineage_row_bytes=schema_lineage_row_bytes,
            migrated_records_rate=migrated_records_rate,
            shard_count=shard_count,
        )

    def accuracy_improvement_tracking_plan(
        self,
        *,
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
        return _generated_accuracy_improvement_tracking_plan(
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

    def provenance_audit_ledger_plan(
        self,
        *,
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
        return _generated_provenance_audit_ledger_plan(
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

    def user_topic_intent_ledger_plan(
        self,
        *,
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
        return _generated_user_topic_intent_ledger_plan(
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

    def spec_compilation_readiness_plan(
        self,
        *,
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
        return _generated_spec_compilation_readiness_plan(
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

    def recurring_schedule_capacity_plan(
        self,
        *,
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
        return _generated_recurring_schedule_capacity_plan(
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

    def monitoring_window_capacity_plan(
        self,
        *,
        expected_site_count: int = 100_000,
        topics_per_site: int = 5,
        monitoring_window_hours: int = 6,
        average_interval_hours: int = 24,
        average_urls_per_run: int = 50,
        average_monitoring_row_bytes: int = 192,
        worker_count: int = 2_000,
        shard_count: int = 2048,
    ) -> dict[str, object]:
        return _generated_monitoring_window_capacity_plan(
            expected_site_count=expected_site_count,
            topics_per_site=topics_per_site,
            monitoring_window_hours=monitoring_window_hours,
            average_interval_hours=average_interval_hours,
            average_urls_per_run=average_urls_per_run,
            average_monitoring_row_bytes=average_monitoring_row_bytes,
            worker_count=worker_count,
            shard_count=shard_count,
        )

    def monitoring_change_evidence_plan(
        self,
        *,
        expected_site_count: int = 100_000,
        topics_per_site: int = 5,
        retained_monitoring_window_count: int = 30,
        average_runs_per_monitoring_window: int = 1,
        drift_candidate_rate: float = 0.12,
        average_change_evidence_row_bytes: int = 224,
        shard_count: int = 2048,
    ) -> dict[str, object]:
        return _generated_monitoring_change_evidence_plan(
            expected_site_count=expected_site_count,
            topics_per_site=topics_per_site,
            retained_monitoring_window_count=retained_monitoring_window_count,
            average_runs_per_monitoring_window=average_runs_per_monitoring_window,
            drift_candidate_rate=drift_candidate_rate,
            average_change_evidence_row_bytes=average_change_evidence_row_bytes,
            shard_count=shard_count,
        )

    def generated_repair_plan(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_generated_repair_plan(summaries), limit=limit, truncated=truncated)

    def promotion_readiness_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows, truncated = self._recent_runs(db, limit=limit)
        summaries = [serialize_generated_script_run_summary(row) for row in rows]
        return self._with_input_run_window(_promotion_readiness_profile(summaries), limit=limit, truncated=truncated)

    def generated_crawler_deployment_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        script_limit = min(max(int(limit), 1), 100)
        sampled_scripts = (
            db.query(CrawlerScript)
            .order_by(CrawlerScript.id.desc())
            .limit(script_limit + 1)
            .all()
        )
        scripts = sampled_scripts[:script_limit]
        script_truncated = len(sampled_scripts) > script_limit
        rows, run_truncated = self._recent_runs(db, limit=script_limit)
        run_summaries = [serialize_generated_script_run_summary(row) for row in rows]
        promotion_profile = _promotion_readiness_profile(run_summaries, candidate_profile_limit=script_limit)
        promotion_by_script = {
            int(profile["script_id"]): profile
            for profile in promotion_profile["candidate_profiles"]
            if _int_summary_value(profile.get("script_id")) is not None
        }
        registry_status_counts = Counter(_script_registry_status(script) for script in scripts)
        deployment_status_counts: dict[str, int] = {}
        script_profiles: list[dict[str, object]] = []
        for script in scripts:
            script_id = int(script.id)
            registry_status = _script_registry_status(script)
            promotion = promotion_by_script.get(script_id)
            script_profile = _generated_crawler_deployment_script_profile(
                script_id=script_id,
                registry_status=registry_status,
                is_active=bool(getattr(script, "is_active", False)),
                promotion=promotion,
            )
            deployment_status = str(script_profile["deployment_status"])
            deployment_status_counts[deployment_status] = deployment_status_counts.get(deployment_status, 0) + 1
            script_profiles.append(script_profile)

        script_profiles.sort(
            key=lambda item: (
                _generated_deployment_status_sort_key(str(item["deployment_status"])),
                int(item["script_id"]),
            )
        )
        return {
            "profile": GENERATED_CRAWLER_DEPLOYMENT_PROFILE,
            "source": "crawler_scripts_and_generated_script_runs",
            "script_limit": script_limit,
            "script_count": len(scripts),
            "script_truncated": script_truncated,
            "input_run_limit": script_limit,
            "input_run_count": len(rows),
            "input_run_truncated": run_truncated,
            "active_script_count": int(registry_status_counts.get("active", 0)),
            "registry_status_counts": dict(sorted(registry_status_counts.items())),
            "promotion_status_counts": promotion_profile["promotion_status_counts"],
            "deployment_status_counts": dict(sorted(deployment_status_counts.items())),
            "script_profiles": script_profiles,
            "limitations": [
                "compact_deployment_profile_only",
                "recent_runs_only",
                "bounded_scripts_only",
                "not_dagster_asset_graph",
                "not_schedule_runtime",
                "not_auto_script_promotion",
                "not_raw_validation_store",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def generated_crawler_automation_plan(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        candidate_limit = min(max(int(limit), 1), 100)
        deployment_profile = self.generated_crawler_deployment_profile(db, limit=candidate_limit)
        script_profiles = [
            profile for profile in deployment_profile.get("script_profiles", []) if isinstance(profile, dict)
        ]
        automation_status_counts: dict[str, int] = {}
        skipped_script_count = 0
        candidates: list[dict[str, object]] = []
        for script_profile in script_profiles:
            deployment_status = _optional_str(script_profile.get("deployment_status"))
            if deployment_status == "active":
                candidates.append(
                    _generated_crawler_automation_candidate(
                        script_profile,
                        automation_kind="schedule",
                        automation_status="schedule_candidate",
                        trigger="active_script_periodic_run",
                    )
                )
                automation_status_counts["schedule_candidate"] = (
                    automation_status_counts.get("schedule_candidate", 0) + 1
                )
            elif deployment_status == "ready_for_review":
                candidates.append(
                    _generated_crawler_automation_candidate(
                        script_profile,
                        automation_kind="sensor",
                        automation_status="sensor_candidate",
                        trigger="deployment_ready_for_manual_review",
                    )
                )
                automation_status_counts["sensor_candidate"] = (
                    automation_status_counts.get("sensor_candidate", 0) + 1
                )
            elif deployment_status == "needs_repair":
                candidates.append(
                    _generated_crawler_automation_candidate(
                        script_profile,
                        automation_kind="repair",
                        automation_status="repair_candidate",
                        trigger="validation_blockers_present",
                        include_blockers=True,
                    )
                )
                automation_status_counts["repair_candidate"] = (
                    automation_status_counts.get("repair_candidate", 0) + 1
                )
            else:
                skipped_script_count += 1
                automation_status_counts["skipped"] = automation_status_counts.get("skipped", 0) + 1

        candidate_preview = candidates[:candidate_limit]
        schedule_candidates = [
            candidate for candidate in candidate_preview if candidate.get("automation_kind") == "schedule"
        ]
        sensor_candidates = [
            candidate for candidate in candidate_preview if candidate.get("automation_kind") == "sensor"
        ]
        repair_candidates = [
            candidate for candidate in candidate_preview if candidate.get("automation_kind") == "repair"
        ]
        return {
            "profile": GENERATED_CRAWLER_AUTOMATION_PLAN_PROFILE,
            "source": "generated_crawler_deployment_profile",
            "deployment_profile": {
                "profile": deployment_profile.get("profile"),
                "script_limit": deployment_profile.get("script_limit"),
                "script_count": deployment_profile.get("script_count"),
                "script_truncated": deployment_profile.get("script_truncated"),
                "input_run_limit": deployment_profile.get("input_run_limit"),
                "input_run_count": deployment_profile.get("input_run_count"),
                "input_run_truncated": deployment_profile.get("input_run_truncated"),
                "deployment_status_counts": deployment_profile.get("deployment_status_counts", {}),
            },
            "candidate_limit": candidate_limit,
            "candidate_count": len(candidate_preview),
            "candidate_total_count": len(candidates),
            "candidate_truncated": bool(deployment_profile.get("script_truncated")),
            "schedule_candidate_count": len(schedule_candidates),
            "sensor_candidate_count": len(sensor_candidates),
            "repair_candidate_count": len(repair_candidates),
            "skipped_script_count": skipped_script_count,
            "automation_status_counts": dict(sorted(automation_status_counts.items())),
            "run_key_policy": {
                "profile": "dagster-inspired-generated-crawler-run-key-policy-v1",
                "dedupe_scope": "automation_kind_script_id_latest_run_id_deployment_status",
                "advisory_only": True,
            },
            "cursor_plan": {
                "profile": "dagster-inspired-generated-crawler-cursor-plan-v1",
                "cursor_source": "deployment_profile.script_profiles.latest_run_id",
                "stored_cursor": None,
                "advisory_only": True,
            },
            "schedule_candidates": schedule_candidates,
            "sensor_candidates": sensor_candidates,
            "repair_candidates": repair_candidates,
            "limitations": [
                "compact_automation_plan_only",
                "derived_from_deployment_profile",
                "not_schedule_runtime",
                "not_sensor_daemon",
                "not_persistent_cursor_store",
                "not_run_launcher",
                "not_auto_script_promotion",
                "not_raw_validation_store",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def recurring_schedule_readiness_profile(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        schedule_limit = min(max(int(limit), 1), 100)
        plan = self.generated_crawler_automation_plan(db, limit=schedule_limit)
        schedule_candidates = [
            candidate
            for candidate in plan.get("schedule_candidates", [])
            if isinstance(candidate, dict)
        ][:schedule_limit]
        readiness_status_counts: dict[str, int] = {}
        request_status_counts: dict[str, int] = {}
        schedule_profiles: list[dict[str, object]] = []
        ready_schedule_count = 0
        queued_schedule_count = 0
        blocked_schedule_count = 0

        for candidate in schedule_candidates:
            run_key = _optional_str(candidate.get("run_key"))
            latest_run_id = _int_summary_value(candidate.get("latest_run_id"))
            existing_request = None
            if run_key is not None:
                existing_request = (
                    db.query(GeneratedCrawlerAutomationRequest)
                    .filter(GeneratedCrawlerAutomationRequest.run_key == run_key)
                    .one_or_none()
                )
            existing_request_status = (
                _optional_str(getattr(existing_request, "request_status", None)) if existing_request is not None else None
            )
            blockers: list[str] = []
            if latest_run_id is None:
                blockers.append("missing_latest_generated_run")
            if existing_request_status is not None:
                blockers.append("schedule_request_already_recorded")

            if existing_request_status is not None:
                readiness_status = "already_queued"
                queued_schedule_count += 1
                request_status_counts[existing_request_status] = request_status_counts.get(existing_request_status, 0) + 1
            elif blockers:
                readiness_status = "blocked"
                blocked_schedule_count += 1
            else:
                readiness_status = "schedule_ready"
                ready_schedule_count += 1
            readiness_status_counts[readiness_status] = readiness_status_counts.get(readiness_status, 0) + 1

            schedule_profiles.append(
                {
                    "script_id": _int_summary_value(candidate.get("script_id")),
                    "latest_run_id": latest_run_id,
                    "run_key": run_key,
                    "deployment_status": _optional_str(candidate.get("deployment_status")),
                    "automation_status": _optional_str(candidate.get("automation_status")),
                    "trigger": _optional_str(candidate.get("trigger")),
                    "existing_request_status": existing_request_status,
                    "readiness_status": readiness_status,
                    "blockers": blockers,
                }
            )

        if ready_schedule_count > 0:
            overall_status = "ready"
        elif queued_schedule_count > 0 and blocked_schedule_count == 0:
            overall_status = "already_queued"
        elif schedule_candidates:
            overall_status = "blocked"
        else:
            overall_status = "no_schedule_candidates"

        return {
            "profile": GENERATED_RECURRING_SCHEDULE_READINESS_PROFILE,
            "source": "generated_crawler_automation_plan_and_request_ledger",
            "schedule_limit": schedule_limit,
            "schedule_candidate_count": len(schedule_candidates),
            "schedule_candidate_total_count": _int_summary_value(plan.get("schedule_candidate_count")) or 0,
            "schedule_candidate_truncated": bool(plan.get("candidate_truncated")),
            "schedule_readiness": {
                "status": overall_status,
                "ready_schedule_count": ready_schedule_count,
                "queued_schedule_count": queued_schedule_count,
                "blocked_schedule_count": blocked_schedule_count,
            },
            "readiness_status_counts": dict(sorted(readiness_status_counts.items())),
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "automation_plan": {
                "profile": plan.get("profile"),
                "candidate_limit": plan.get("candidate_limit"),
                "candidate_count": plan.get("candidate_count"),
                "candidate_total_count": plan.get("candidate_total_count"),
                "candidate_truncated": plan.get("candidate_truncated"),
                "automation_status_counts": plan.get("automation_status_counts", {}),
            },
            "activation_gate": {
                "profile": "dagster-kubernetes-cronjob-inspired-generated-schedule-activation-gate-v1",
                "requires_active_script": True,
                "requires_latest_generated_run": True,
                "requires_idempotent_run_key": True,
                "creates_automation_requests": False,
                "launches_crawlers": False,
            },
            "schedule_profiles": schedule_profiles,
            "limitations": [
                "read_only_schedule_readiness_profile",
                "derived_from_automation_plan",
                "bounded_schedule_profiles",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_automation_request_creation",
                "not_crawler_execution",
                "not_persistent_cursor_store",
                "not_auto_script_promotion",
                "not_raw_validation_store",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
                "raw_prompts_not_returned",
                "raw_completions_not_returned",
            ],
        }

    def record_generated_crawler_automation_requests(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        plan = self.generated_crawler_automation_plan(db, limit=request_limit)
        candidates = _generated_crawler_automation_plan_candidates(plan)
        request_status_counts: dict[str, int] = {}
        request_summaries: list[dict[str, object]] = []
        inserted_request_count = 0
        already_recorded_request_count = 0
        for candidate in candidates:
            run_key = _optional_str(candidate.get("run_key"))
            script_id = _int_summary_value(candidate.get("script_id"))
            if run_key is None or script_id is None:
                continue
            existing = (
                db.query(GeneratedCrawlerAutomationRequest)
                .filter(GeneratedCrawlerAutomationRequest.run_key == run_key)
                .one_or_none()
            )
            if existing is not None:
                request_status = "already_recorded"
                already_recorded_request_count += 1
                row = existing
            else:
                request_status = "inserted"
                inserted_request_count += 1
                row = GeneratedCrawlerAutomationRequest(
                    run_key=run_key,
                    script_id=script_id,
                    latest_run_id=_int_summary_value(candidate.get("latest_run_id")),
                    automation_kind=_optional_str(candidate.get("automation_kind")) or "unknown",
                    automation_status=_optional_str(candidate.get("automation_status")) or "unknown",
                    deployment_status=_optional_str(candidate.get("deployment_status")) or "unknown",
                    trigger=_optional_str(candidate.get("trigger")) or "unknown",
                    request_status="pending",
                    request_json=_generated_crawler_automation_request_json(plan=plan, candidate=candidate),
                )
                db.add(row)
                flush = getattr(db, "flush", None)
                if callable(flush):
                    flush()
            request_status_counts[request_status] = request_status_counts.get(request_status, 0) + 1
            request_summaries.append(
                _serialize_generated_crawler_automation_request(row, request_status=request_status)
            )
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_LEDGER_PROFILE,
            "source": "generated_crawler_automation_plan",
            "request_limit": request_limit,
            "input_candidate_count": _int_summary_value(plan.get("candidate_count")) or 0,
            "input_candidate_total_count": _int_summary_value(plan.get("candidate_total_count")) or 0,
            "input_candidate_truncated": bool(plan.get("candidate_truncated")),
            "request_count": len(request_summaries),
            "inserted_request_count": inserted_request_count,
            "already_recorded_request_count": already_recorded_request_count,
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "requests": request_summaries,
            "limitations": [
                "request_ledger_only",
                "derived_from_automation_plan",
                "not_workflow_runtime",
                "not_schedule_daemon",
                "not_crawler_execution",
                "not_persistent_cursor_store",
                "not_atomic_database_upsert",
                "not_auto_script_promotion",
                "not_raw_validation_store",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def list_generated_crawler_automation_requests(
        self,
        db: Session,
        *,
        limit: int = 20,
        status: str | None = None,
        automation_kind: str | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        status_filter = _optional_str(status)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        query = db.query(GeneratedCrawlerAutomationRequest)
        if status_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.request_status == status_filter)
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        request_status_counts: dict[str, int] = {}
        automation_kind_counts: dict[str, int] = {}
        request_summaries: list[dict[str, object]] = []
        for row in rows:
            request_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
            automation_kind = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            request_status_counts[request_status] = request_status_counts.get(request_status, 0) + 1
            automation_kind_counts[automation_kind] = automation_kind_counts.get(automation_kind, 0) + 1
            request_summaries.append(
                _serialize_generated_crawler_automation_request(
                    row,
                    request_status=request_status,
                    include_requested_at=True,
                )
            )
        result = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_LIST_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "request_status_filter": status_filter,
            "request_count": len(request_summaries),
            "request_truncated": len(sampled_rows) > request_limit,
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "requests": request_summaries,
            "limitations": [
                "read_only_ledger_view",
                "bounded_preview",
                "not_workflow_runtime",
                "not_schedule_daemon",
                "not_crawler_execution",
                "not_request_claim",
                "not_worker_lease",
                "not_persistent_cursor_store",
                "not_auto_script_promotion",
                "not_raw_validation_store",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_queue_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        observed_at = now or datetime.now(timezone.utc)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "pending"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        pending_kind_counts: dict[str, int] = {}
        pending_age_buckets = _empty_generated_crawler_pending_age_buckets()
        kind_profiles: dict[str, dict[str, object]] = {}
        kind_oldest_times: dict[str, datetime] = {}
        oldest_pending_at: datetime | None = None

        for row in rows:
            requested_at = getattr(row, "requested_at", None)
            if isinstance(requested_at, datetime) and (
                oldest_pending_at is None or requested_at < oldest_pending_at
            ):
                oldest_pending_at = requested_at
            age_seconds = (
                max(0, int((observed_at - requested_at).total_seconds()))
                if isinstance(requested_at, datetime)
                else None
            )
            automation_kind_name = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            pending_kind_counts[automation_kind_name] = pending_kind_counts.get(automation_kind_name, 0) + 1
            if age_seconds is not None:
                pending_age_buckets[_generated_crawler_pending_age_bucket(age_seconds)] += 1
            kind_profile = kind_profiles.setdefault(
                automation_kind_name,
                {
                    "pending_request_count": 0,
                    "oldest_pending_at": None,
                    "oldest_pending_age_seconds": None,
                    "pending_age_buckets": _empty_generated_crawler_pending_age_buckets(),
                    "next_request_id": None,
                },
            )
            kind_profile["pending_request_count"] = int(kind_profile["pending_request_count"]) + 1
            if age_seconds is not None:
                kind_profile["pending_age_buckets"][_generated_crawler_pending_age_bucket(age_seconds)] += 1
            kind_oldest = kind_oldest_times.get(automation_kind_name)
            if isinstance(requested_at, datetime) and (kind_oldest is None or requested_at < kind_oldest):
                kind_oldest_times[automation_kind_name] = requested_at
                kind_profile["oldest_pending_at"] = requested_at.isoformat()
                kind_profile["oldest_pending_age_seconds"] = max(0, int((observed_at - requested_at).total_seconds()))
                kind_profile["next_request_id"] = _int_summary_value(getattr(row, "id", None))

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True}
        if automation_kind_filter is not None:
            execution_policy["automation_kind_filter"] = automation_kind_filter
        result = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_QUEUE_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "observed_at": observed_at.isoformat(),
            "pending_request_count": len(rows),
            "pending_sample_truncated": len(sampled_rows) > request_limit,
            "pending_kind_counts": dict(sorted(pending_kind_counts.items())),
            "oldest_pending_at": oldest_pending_at.isoformat() if oldest_pending_at is not None else None,
            "oldest_pending_age_seconds": (
                max(0, int((observed_at - oldest_pending_at).total_seconds()))
                if oldest_pending_at is not None
                else None
            ),
            "pending_age_buckets": pending_age_buckets,
            "kind_profiles": dict(sorted(kind_profiles.items())),
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_queue_profile",
                "bounded_pending_sample",
                "not_full_ledger_scan",
                "not_request_claim",
                "not_worker_lease",
                "not_claim_token_creation",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_worker_heartbeat_loop",
                "not_cursor_advancement",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_health_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        max_stalled_count: int = 3,
        automation_kind: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        stalled_limit = _bounded_generated_crawler_max_stalled_count(max_stalled_count)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        observed_at = now or datetime.now(timezone.utc)
        query = db.query(GeneratedCrawlerAutomationRequest)
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        request_status_counts: dict[str, int] = {}
        automation_kind_counts: dict[str, int] = {}
        claimed_request_count = 0
        renewable_claim_count = 0
        stale_claim_count = 0
        max_stalled_risk_count = 0
        dead_lettered_request_count = 0
        heartbeat_reported_claim_count = 0
        heartbeat_missing_claim_count = 0
        latest_heartbeat_at: datetime | None = None
        worker_stage_counts: dict[str, int] = {}
        stale_requests: list[dict[str, object]] = []
        dead_lettered_requests: list[dict[str, object]] = []

        for row in rows:
            request_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
            automation_kind = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            request_status_counts[request_status] = request_status_counts.get(request_status, 0) + 1
            automation_kind_counts[automation_kind] = automation_kind_counts.get(automation_kind, 0) + 1

            if request_status == "claimed":
                claimed_request_count += 1
                claim_expires_at = getattr(row, "claim_expires_at", None)
                if _generated_crawler_claim_expired(claim_expires_at, observed_at):
                    stale_claim_count += 1
                    if (_int_summary_value(getattr(row, "claim_count", None)) or 0) >= stalled_limit:
                        max_stalled_risk_count += 1
                    stale_requests.append(
                        _serialize_generated_crawler_automation_request(
                            row,
                            request_status=request_status,
                            include_requested_at=True,
                            include_claim_metadata=True,
                        )
                    )
                else:
                    renewable_claim_count += 1
                heartbeat = _generated_crawler_heartbeat_metadata(row)
                if heartbeat is None:
                    heartbeat_missing_claim_count += 1
                else:
                    heartbeat_reported_claim_count += 1
                    heartbeat_at = heartbeat.get("heartbeat_at")
                    if isinstance(heartbeat_at, datetime) and (
                        latest_heartbeat_at is None or heartbeat_at > latest_heartbeat_at
                    ):
                        latest_heartbeat_at = heartbeat_at
                    worker_stage = _optional_str(heartbeat.get("worker_stage"))
                    if worker_stage is not None:
                        worker_stage_counts[worker_stage] = worker_stage_counts.get(worker_stage, 0) + 1
            if request_status == "failed" and _generated_crawler_dead_letter_completion(row):
                dead_lettered_request_count += 1
                dead_lettered_requests.append(
                    _serialize_generated_crawler_automation_request(
                        row,
                        request_status=request_status,
                        include_requested_at=True,
                        include_claim_metadata=True,
                        include_completion_metadata=True,
                    )
                )

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_HEALTH_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "max_stalled_count": stalled_limit,
            "sampled_request_count": len(rows),
            "request_sample_truncated": len(sampled_rows) > request_limit,
            "observed_at": observed_at.isoformat(),
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "claim_pressure": {
                "claimed_request_count": claimed_request_count,
                "renewable_claim_count": renewable_claim_count,
                "stale_claim_count": stale_claim_count,
                "max_stalled_risk_count": max_stalled_risk_count,
                "dead_lettered_request_count": dead_lettered_request_count,
            },
            "heartbeat_pressure": {
                "heartbeat_reported_claim_count": heartbeat_reported_claim_count,
                "heartbeat_missing_claim_count": heartbeat_missing_claim_count,
                "latest_heartbeat_at": latest_heartbeat_at.isoformat() if latest_heartbeat_at is not None else None,
                "latest_heartbeat_age_seconds": (
                    max(0, int((observed_at - latest_heartbeat_at).total_seconds()))
                    if latest_heartbeat_at is not None
                    else None
                ),
                "worker_stage_counts": dict(sorted(worker_stage_counts.items())),
            },
            "stale_requests": stale_requests,
            "dead_lettered_requests": dead_lettered_requests,
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_health_profile",
                "bounded_recent_sample",
                "not_full_ledger_scan",
                "not_reclaim_operation",
                "not_request_claim",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_worker_heartbeat_loop",
                "not_worker_liveness_probe",
                "not_background_reclaim_scheduler",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_dead_letter_review(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        automation_kind_counts: dict[str, int] = {}
        completion_profile_counts: dict[str, int] = {}
        failure_reason_counts: dict[str, int] = {}
        review_cards: list[dict[str, object]] = []
        dead_lettered_request_count = 0

        for row in rows:
            automation_kind = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            automation_kind_counts[automation_kind] = automation_kind_counts.get(automation_kind, 0) + 1
            completion_profile = _generated_crawler_completion_profile(row)
            completion_profile_counts[completion_profile] = completion_profile_counts.get(completion_profile, 0) + 1
            failure_reason = _generated_crawler_failure_reason(row)
            if failure_reason is not None:
                failure_reason_counts[failure_reason] = failure_reason_counts.get(failure_reason, 0) + 1
            if _generated_crawler_dead_letter_completion(row):
                dead_lettered_request_count += 1
            review_cards.append(_generated_crawler_dead_letter_review_card(row))

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True, "retry_request": False}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_DEAD_LETTER_REVIEW_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "request_status_filter": "failed",
            "failed_request_count": len(rows),
            "review_truncated": len(sampled_rows) > request_limit,
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "completion_profile_counts": dict(sorted(completion_profile_counts.items())),
            "failure_reason_counts": dict(sorted(failure_reason_counts.items())),
            "dead_lettered_request_count": dead_lettered_request_count,
            "review_cards": review_cards,
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_dead_letter_review",
                "bounded_recent_sample",
                "not_full_ledger_scan",
                "not_reclaim_operation",
                "not_retry_operation",
                "not_request_claim",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_worker_heartbeat_loop",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_completion_outcome_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status.in_(("completed", "failed"))
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        completion_status_counts: dict[str, int] = {}
        automation_kind_counts: dict[str, int] = {}
        failure_reason_counts: dict[str, int] = {}
        kind_outcome_profiles: dict[str, dict[str, object]] = {}
        dead_lettered_request_count = 0

        for row in rows:
            automation_kind_name = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            completion_status = _optional_str(getattr(row, "completion_status", None))
            if completion_status is None:
                completion_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
            completion_status_counts[completion_status] = completion_status_counts.get(completion_status, 0) + 1
            automation_kind_counts[automation_kind_name] = automation_kind_counts.get(automation_kind_name, 0) + 1
            kind_profile = kind_outcome_profiles.setdefault(
                automation_kind_name,
                {
                    "terminal_request_count": 0,
                    "completion_status_counts": {},
                    "failure_reason_counts": {},
                    "dead_lettered_request_count": 0,
                },
            )
            kind_profile["terminal_request_count"] = int(kind_profile["terminal_request_count"]) + 1
            kind_status_counts = kind_profile["completion_status_counts"]
            kind_status_counts[completion_status] = kind_status_counts.get(completion_status, 0) + 1
            failure_reason = _generated_crawler_failure_reason(row)
            if failure_reason is not None:
                failure_reason_counts[failure_reason] = failure_reason_counts.get(failure_reason, 0) + 1
                kind_failure_counts = kind_profile["failure_reason_counts"]
                kind_failure_counts[failure_reason] = kind_failure_counts.get(failure_reason, 0) + 1
            if _generated_crawler_dead_letter_completion(row):
                dead_lettered_request_count += 1
                kind_profile["dead_lettered_request_count"] = int(kind_profile["dead_lettered_request_count"]) + 1

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True, "retry_request": False}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_COMPLETION_OUTCOME_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "terminal_request_count": len(rows),
            "terminal_sample_truncated": len(sampled_rows) > request_limit,
            "completion_status_counts": dict(sorted(completion_status_counts.items())),
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "failure_reason_counts": dict(sorted(failure_reason_counts.items())),
            "dead_lettered_request_count": dead_lettered_request_count,
            "kind_outcome_profiles": {
                key: {
                    "terminal_request_count": value["terminal_request_count"],
                    "completion_status_counts": dict(sorted(value["completion_status_counts"].items())),
                    "failure_reason_counts": dict(sorted(value["failure_reason_counts"].items())),
                    "dead_lettered_request_count": value["dead_lettered_request_count"],
                }
                for key, value in sorted(kind_outcome_profiles.items())
            },
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_completion_outcome_profile",
                "bounded_terminal_sample",
                "not_full_ledger_scan",
                "not_retry_operation",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_auto_script_promotion",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_improvement_priority_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        automation_kind_counts: dict[str, int] = {}
        failure_reason_counts: dict[str, int] = {}
        repair_action_counts: dict[str, int] = {}
        action_profiles: dict[str, dict[str, object]] = {}

        for row in rows:
            automation_kind_name = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            automation_kind_counts[automation_kind_name] = automation_kind_counts.get(automation_kind_name, 0) + 1
            failure_reason = _generated_crawler_failure_reason(row) or "unknown_failure"
            failure_reason_counts[failure_reason] = failure_reason_counts.get(failure_reason, 0) + 1
            repair_action = _generated_crawler_improvement_repair_action(row, failure_reason=failure_reason)
            repair_action_counts[repair_action] = repair_action_counts.get(repair_action, 0) + 1
            profile = action_profiles.setdefault(
                repair_action,
                {
                    "failed_request_count": 0,
                    "automation_kind_counts": {},
                    "failure_reason_counts": {},
                    "dead_lettered_request_count": 0,
                    "sample_request_ids": [],
                },
            )
            profile["failed_request_count"] = int(profile["failed_request_count"]) + 1
            profile_kind_counts = profile["automation_kind_counts"]
            profile_kind_counts[automation_kind_name] = profile_kind_counts.get(automation_kind_name, 0) + 1
            profile_reason_counts = profile["failure_reason_counts"]
            profile_reason_counts[failure_reason] = profile_reason_counts.get(failure_reason, 0) + 1
            if _generated_crawler_dead_letter_completion(row):
                profile["dead_lettered_request_count"] = int(profile["dead_lettered_request_count"]) + 1
            sample_request_ids = profile["sample_request_ids"]
            if len(sample_request_ids) < 5:
                request_id = _int_summary_value(getattr(row, "id", None))
                if request_id is not None:
                    sample_request_ids.append(request_id)

        ranked_profiles = sorted(
            action_profiles.items(),
            key=lambda item: (
                -int(item[1]["dead_lettered_request_count"]),
                -int(item[1]["failed_request_count"]),
                _generated_crawler_improvement_action_rank(item[0]),
                item[0],
            ),
        )
        improvement_priority_profiles = []
        for priority_rank, (repair_action, value) in enumerate(ranked_profiles, start=1):
            improvement_priority_profiles.append(
                {
                    "repair_action": repair_action,
                    "priority_rank": priority_rank,
                    "failed_request_count": value["failed_request_count"],
                    "automation_kind_counts": dict(sorted(value["automation_kind_counts"].items())),
                    "failure_reason_counts": dict(sorted(value["failure_reason_counts"].items())),
                    "dead_lettered_request_count": value["dead_lettered_request_count"],
                    "sample_request_ids": list(value["sample_request_ids"]),
                }
            )

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True, "retry_request": False}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_IMPROVEMENT_PRIORITY_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "failed_request_count": len(rows),
            "failed_sample_truncated": len(sampled_rows) > request_limit,
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "failure_reason_counts": dict(sorted(failure_reason_counts.items())),
            "repair_action_counts": dict(sorted(repair_action_counts.items())),
            "improvement_priority_profiles": improvement_priority_profiles,
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_improvement_priority_profile",
                "bounded_failed_sample",
                "not_full_ledger_scan",
                "not_retry_operation",
                "not_requeue_operation",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_auto_script_promotion",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def generated_crawler_automation_request_repair_advisory_preview(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
        repair_action: str | None = None,
        failure_reason: str | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        repair_action_filter = _optional_generated_crawler_repair_action(repair_action)
        failure_reason_filter = _optional_generated_crawler_failure_reason_filter(failure_reason)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        repair_action_counts: dict[str, int] = {}
        advisory_repair_items: list[dict[str, object]] = []

        for priority_rank, row in enumerate(rows, start=1):
            failure_reason = _generated_crawler_failure_reason(row) or "unknown_failure"
            if failure_reason_filter is not None and failure_reason != failure_reason_filter:
                continue
            repair_action = _generated_crawler_improvement_repair_action(row, failure_reason=failure_reason)
            if repair_action_filter is not None and repair_action != repair_action_filter:
                continue
            repair_action_counts[repair_action] = repair_action_counts.get(repair_action, 0) + 1
            advisory_repair_items.append(
                _generated_crawler_repair_advisory_item(
                    row,
                    repair_action=repair_action,
                    advisory_priority_rank=priority_rank,
                )
            )

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True, "retry_request": False}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_REPAIR_ADVISORY_PREVIEW_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "failed_request_count": len(advisory_repair_items),
            "failed_sample_truncated": len(sampled_rows) > request_limit,
            "repair_action_counts": dict(sorted(repair_action_counts.items())),
            "advisory_repair_items": advisory_repair_items,
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_repair_advisory_preview",
                "bounded_failed_sample",
                "not_full_ledger_scan",
                "not_retry_operation",
                "not_requeue_operation",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_auto_script_promotion",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        if repair_action_filter is not None:
            result["repair_action_filter"] = repair_action_filter
            execution_policy["repair_action_filter"] = repair_action_filter
        if failure_reason_filter is not None:
            result["failure_reason_filter"] = failure_reason_filter
            execution_policy["failure_reason_filter"] = failure_reason_filter
        return result

    def generated_crawler_automation_request_retry_backoff_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        automation_kind: str | None = None,
        max_retry_count: int = 3,
        initial_backoff_seconds: int = 300,
        max_backoff_seconds: int = 3600,
        now: datetime | None = None,
    ) -> dict[str, object]:
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        retry_limit = _bounded_generated_crawler_retry_count(max_retry_count)
        initial_backoff = _bounded_generated_crawler_backoff_seconds(
            initial_backoff_seconds,
            field_name="initial_backoff_seconds",
        )
        max_backoff = _bounded_generated_crawler_backoff_seconds(
            max_backoff_seconds,
            field_name="max_backoff_seconds",
        )
        if max_backoff < initial_backoff:
            raise ValueError("max_backoff_seconds must be >= initial_backoff_seconds")
        observed_at = now or datetime.now(timezone.utc)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        retry_status_counts: dict[str, int] = {}
        automation_kind_counts: dict[str, int] = {}
        failure_reason_counts: dict[str, int] = {}
        backoff_bucket_counts = _empty_generated_crawler_retry_backoff_buckets()
        retry_ready_count = 0
        retry_waiting_count = 0
        retry_exhausted_count = 0
        manual_review_required_count = 0
        retry_candidate_profiles: list[dict[str, object]] = []

        for row in rows:
            automation_kind_name = _optional_str(getattr(row, "automation_kind", None)) or "unknown"
            automation_kind_counts[automation_kind_name] = automation_kind_counts.get(automation_kind_name, 0) + 1
            failure_reason = _generated_crawler_failure_reason(row) or "unknown_failure"
            failure_reason_counts[failure_reason] = failure_reason_counts.get(failure_reason, 0) + 1
            retry_status, retry_profile = _generated_crawler_retry_backoff_profile_item(
                row,
                failure_reason=failure_reason,
                max_retry_count=retry_limit,
                initial_backoff_seconds=initial_backoff,
                max_backoff_seconds=max_backoff,
                observed_at=observed_at,
            )
            retry_status_counts[retry_status] = retry_status_counts.get(retry_status, 0) + 1
            if retry_status == "retry_ready":
                retry_ready_count += 1
            elif retry_status == "retry_waiting":
                retry_waiting_count += 1
                wait_seconds = _int_summary_value(retry_profile.get("retry_after_seconds"))
                if wait_seconds is not None:
                    backoff_bucket_counts[_generated_crawler_retry_backoff_bucket(wait_seconds)] += 1
            elif retry_status == "retry_exhausted":
                retry_exhausted_count += 1
            elif retry_status == "manual_review_required":
                manual_review_required_count += 1
            retry_candidate_profiles.append(retry_profile)

        execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True, "retry_request": False}
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_BACKOFF_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "failed_request_count": len(rows),
            "failed_sample_truncated": len(sampled_rows) > request_limit,
            "observed_at": observed_at.isoformat(),
            "retry_policy": {
                "reference_model": "airflow_retry_exponential_backoff_and_argo_retry_strategy",
                "max_retry_count": retry_limit,
                "initial_backoff_seconds": initial_backoff,
                "max_backoff_seconds": max_backoff,
                "retryable_failure_reasons": ["worker_failed", "runtime_error", "timeout", "unknown_failure"],
                "manual_review_failure_reasons": [
                    "max_stalled_count_exceeded",
                    "schema_validation_failed",
                    "quality_validation_failed",
                ],
                "computed_from_fields": [
                    "generated_crawler_automation_requests.completion_json",
                    "generated_crawler_automation_requests.completed_at",
                    "generated_crawler_automation_requests.claim_count",
                ],
            },
            "retry_status_counts": dict(sorted(retry_status_counts.items())),
            "automation_kind_counts": dict(sorted(automation_kind_counts.items())),
            "failure_reason_counts": dict(sorted(failure_reason_counts.items())),
            "retry_ready_count": retry_ready_count,
            "retry_waiting_count": retry_waiting_count,
            "retry_exhausted_count": retry_exhausted_count,
            "manual_review_required_count": manual_review_required_count,
            "backoff_bucket_counts": backoff_bucket_counts,
            "retry_candidate_profiles": retry_candidate_profiles,
            "execution_policy": execution_policy,
            "limitations": [
                "read_only_retry_backoff_profile",
                "bounded_failed_sample",
                "not_full_ledger_scan",
                "not_retry_operation",
                "not_requeue_operation",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_airflow_dag",
                "not_argo_workflow",
                "not_auto_script_promotion",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def requeue_failed_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        reviewer: str,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_reviewer = _required_generated_crawler_requeue_reviewer(reviewer)
        requeued_at = now or datetime.now(timezone.utc)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _generated_crawler_automation_requeue_response(
                row=None,
                requeue_result="not_found",
                reviewer=normalized_reviewer,
                requeued_at=requeued_at,
                previous_status=None,
                previous_claim_count=0,
            )

        previous_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
        previous_claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
        if previous_status != "failed":
            return _generated_crawler_automation_requeue_response(
                row=row,
                requeue_result="not_requeueable",
                reviewer=normalized_reviewer,
                requeued_at=requeued_at,
                previous_status=previous_status,
                previous_claim_count=previous_claim_count,
            )

        previous_completion = _generated_crawler_previous_completion_metadata(row)
        row.request_status = "pending"
        row.claimed_by_worker = None
        row.claimed_at = None
        row.claim_expires_at = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claim_count = 0
        row.completed_at = None
        row.completion_status = None
        row.completion_json = None
        row.claim_json = {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-metadata-v1",
            "reviewer": normalized_reviewer,
            "requeued_at": requeued_at.isoformat(),
            "previous_status": previous_status,
            "previous_claim_count": previous_claim_count,
            "previous_completion": previous_completion,
            "requeue_action": "failed_to_pending",
            "reset_claim_count": True,
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_requeue_response(
            row=row,
            requeue_result="requeued",
            reviewer=normalized_reviewer,
            requeued_at=requeued_at,
            previous_status=previous_status,
            previous_claim_count=previous_claim_count,
        )

    def requeue_dead_letter_generated_crawler_automation_requests(
        self,
        db: Session,
        *,
        reviewer: str,
        limit: int = 20,
        automation_kind: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_reviewer = _required_generated_crawler_requeue_reviewer(reviewer)
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        requeued_at = now or datetime.now(timezone.utc)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        requeued_requests: list[dict[str, object]] = []
        skipped_request_profiles: list[dict[str, object]] = []
        completion_profile_counts: Counter[str] = Counter()
        previous_claim_count_total = 0

        for row in rows:
            previous_completion = _generated_crawler_previous_completion_metadata(row)
            completion_profile = str(previous_completion.get("completion_profile") or "missing_completion_profile")
            completion_profile_counts[completion_profile] += 1
            previous_claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
            previous_claim_count_total += previous_claim_count
            if not _generated_crawler_dead_letter_completion(row):
                skipped_request_profiles.append(_generated_crawler_dead_letter_requeue_skip_profile(row))
                continue

            previous_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
            row.request_status = "pending"
            row.claimed_by_worker = None
            row.claimed_at = None
            row.claim_expires_at = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.claim_count = 0
            row.completed_at = None
            row.completion_status = None
            row.completion_json = None
            row.claim_json = {
                "profile": "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1",
                "reviewer": normalized_reviewer,
                "requeued_at": requeued_at.isoformat(),
                "previous_status": previous_status,
                "previous_claim_count": previous_claim_count,
                "previous_completion": previous_completion,
                "requeue_action": "dead_letter_failed_to_pending",
                "reset_claim_count": True,
                "execution_policy": {"launch_crawler": False, "dead_letter_requeue": True},
            }
            requeued_requests.append(
                _serialize_generated_crawler_automation_request(
                    row,
                    request_status="pending",
                    include_requested_at=True,
                )
            )

        if requeued_requests:
            commit = getattr(db, "commit", None)
            if callable(commit):
                commit()

        execution_policy: dict[str, object] = {
            "launch_crawler": False,
            "dead_letter_requeue_batch": True,
            "reset_claim_count": True,
        }
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_DEAD_LETTER_REQUEUE_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "reviewer": normalized_reviewer,
            "requeued_at": requeued_at.isoformat(),
            "sampled_failed_request_count": len(rows),
            "dead_letter_requeue_truncated": len(sampled_rows) > request_limit,
            "dead_letter_requeued_count": len(requeued_requests),
            "skipped_request_count": len(skipped_request_profiles),
            "previous_claim_count_total": previous_claim_count_total,
            "completion_profile_counts": dict(sorted(completion_profile_counts.items())),
            "requeued_requests": requeued_requests,
            "skipped_request_profiles": skipped_request_profiles,
            "execution_policy": execution_policy,
            "limitations": [
                "bounded_dead_letter_requeue",
                "skip_locked_failed_scan",
                "dead_letter_metadata_required",
                "failed_request_only",
                "claim_count_reset",
                "not_background_redrive_task",
                "not_bulk_redrive",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_cursor_advancement",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def retry_requeue_failed_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        reviewer: str,
        max_retry_count: int = 3,
        initial_backoff_seconds: int = 300,
        max_backoff_seconds: int = 3600,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_reviewer = _required_generated_crawler_requeue_reviewer(reviewer)
        retry_limit = _bounded_generated_crawler_retry_count(max_retry_count)
        initial_backoff = _bounded_generated_crawler_backoff_seconds(
            initial_backoff_seconds,
            field_name="initial_backoff_seconds",
        )
        max_backoff = _bounded_generated_crawler_backoff_seconds(
            max_backoff_seconds,
            field_name="max_backoff_seconds",
        )
        if max_backoff < initial_backoff:
            raise ValueError("max_backoff_seconds must be >= initial_backoff_seconds")
        requeued_at = now or datetime.now(timezone.utc)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        retry_policy = _generated_crawler_retry_policy_payload(
            max_retry_count=retry_limit,
            initial_backoff_seconds=initial_backoff,
            max_backoff_seconds=max_backoff,
        )
        if row is None:
            return _generated_crawler_automation_retry_requeue_response(
                row=None,
                retry_requeue_result="not_found",
                reviewer=normalized_reviewer,
                requeued_at=requeued_at,
                previous_status=None,
                previous_claim_count=0,
                retry_status=None,
                retry_candidate_profile=None,
                retry_policy=retry_policy,
            )

        previous_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
        previous_claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
        if previous_status != "failed":
            return _generated_crawler_automation_retry_requeue_response(
                row=row,
                retry_requeue_result="not_failed",
                reviewer=normalized_reviewer,
                requeued_at=requeued_at,
                previous_status=previous_status,
                previous_claim_count=previous_claim_count,
                retry_status=None,
                retry_candidate_profile=None,
                retry_policy=retry_policy,
            )

        failure_reason = _generated_crawler_failure_reason(row) or "unknown_failure"
        retry_status, retry_candidate_profile = _generated_crawler_retry_backoff_profile_item(
            row,
            failure_reason=failure_reason,
            max_retry_count=retry_limit,
            initial_backoff_seconds=initial_backoff,
            max_backoff_seconds=max_backoff,
            observed_at=requeued_at,
        )
        if retry_status != "retry_ready":
            return _generated_crawler_automation_retry_requeue_response(
                row=row,
                retry_requeue_result="not_retry_ready",
                reviewer=normalized_reviewer,
                requeued_at=requeued_at,
                previous_status=previous_status,
                previous_claim_count=previous_claim_count,
                retry_status=retry_status,
                retry_candidate_profile=retry_candidate_profile,
                retry_policy=retry_policy,
            )

        previous_completion = _generated_crawler_previous_completion_metadata(row)
        row.request_status = "pending"
        row.claimed_by_worker = None
        row.claimed_at = None
        row.claim_expires_at = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.completed_at = None
        row.completion_status = None
        row.completion_json = None
        row.claim_count = previous_claim_count
        row.claim_json = {
            "profile": "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-metadata-v1",
            "reviewer": normalized_reviewer,
            "requeued_at": requeued_at.isoformat(),
            "previous_status": previous_status,
            "previous_claim_count": previous_claim_count,
            "preserved_claim_count": previous_claim_count,
            "retry_status": retry_status,
            "retry_policy": retry_policy,
            "retry_candidate_profile": retry_candidate_profile,
            "previous_completion": previous_completion,
            "requeue_action": "policy_checked_failed_to_pending_retry",
            "reset_claim_count": False,
            "execution_policy": {"launch_crawler": False, "retry_request": True},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_retry_requeue_response(
            row=row,
            retry_requeue_result="retry_requeued",
            reviewer=normalized_reviewer,
            requeued_at=requeued_at,
            previous_status=previous_status,
            previous_claim_count=previous_claim_count,
            retry_status=retry_status,
            retry_candidate_profile=retry_candidate_profile,
            retry_policy=retry_policy,
        )

    def retry_requeue_ready_generated_crawler_automation_requests(
        self,
        db: Session,
        *,
        reviewer: str,
        limit: int = 20,
        automation_kind: str | None = None,
        max_retry_count: int = 3,
        initial_backoff_seconds: int = 300,
        max_backoff_seconds: int = 3600,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_reviewer = _required_generated_crawler_requeue_reviewer(reviewer)
        request_limit = min(max(int(limit), 1), 100)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        retry_limit = _bounded_generated_crawler_retry_count(max_retry_count)
        initial_backoff = _bounded_generated_crawler_backoff_seconds(
            initial_backoff_seconds,
            field_name="initial_backoff_seconds",
        )
        max_backoff = _bounded_generated_crawler_backoff_seconds(
            max_backoff_seconds,
            field_name="max_backoff_seconds",
        )
        if max_backoff < initial_backoff:
            raise ValueError("max_backoff_seconds must be >= initial_backoff_seconds")
        requeued_at = now or datetime.now(timezone.utc)
        retry_policy = _generated_crawler_retry_policy_payload(
            max_retry_count=retry_limit,
            initial_backoff_seconds=initial_backoff,
            max_backoff_seconds=max_backoff,
        )
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "failed"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        sampled_rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(request_limit + 1)
            .all()
        )
        rows = sampled_rows[:request_limit]
        retry_status_counts: dict[str, int] = {}
        requeued_requests: list[dict[str, object]] = []
        refused_request_profiles: list[dict[str, object]] = []

        for row in rows:
            previous_status = _optional_str(getattr(row, "request_status", None)) or "unknown"
            previous_claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
            failure_reason = _generated_crawler_failure_reason(row) or "unknown_failure"
            retry_status, retry_candidate_profile = _generated_crawler_retry_backoff_profile_item(
                row,
                failure_reason=failure_reason,
                max_retry_count=retry_limit,
                initial_backoff_seconds=initial_backoff,
                max_backoff_seconds=max_backoff,
                observed_at=requeued_at,
            )
            retry_status_counts[retry_status] = retry_status_counts.get(retry_status, 0) + 1
            if retry_status != "retry_ready":
                refused_request_profiles.append(retry_candidate_profile)
                continue

            previous_completion = _generated_crawler_previous_completion_metadata(row)
            row.request_status = "pending"
            row.claimed_by_worker = None
            row.claimed_at = None
            row.claim_expires_at = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.completed_at = None
            row.completion_status = None
            row.completion_json = None
            row.claim_count = previous_claim_count
            row.claim_json = {
                "profile": "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1",
                "reviewer": normalized_reviewer,
                "requeued_at": requeued_at.isoformat(),
                "previous_status": previous_status,
                "previous_claim_count": previous_claim_count,
                "preserved_claim_count": previous_claim_count,
                "retry_status": retry_status,
                "retry_policy": retry_policy,
                "retry_candidate_profile": retry_candidate_profile,
                "previous_completion": previous_completion,
                "requeue_action": "batch_policy_checked_failed_to_pending_retry",
                "reset_claim_count": False,
                "execution_policy": {"launch_crawler": False, "retry_request": True},
            }
            requeued_requests.append(
                _serialize_generated_crawler_automation_request(
                    row,
                    request_status="pending",
                    include_requested_at=True,
                )
            )

        if requeued_requests:
            commit = getattr(db, "commit", None)
            if callable(commit):
                commit()

        execution_policy: dict[str, object] = {
            "launch_crawler": False,
            "retry_requeue_ready_batch": True,
            "policy_checked_retry": True,
            "reset_claim_count": False,
        }
        result: dict[str, object] = {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_REQUEUE_READY_PROFILE,
            "source": "generated_crawler_automation_requests",
            "request_limit": request_limit,
            "reviewer": normalized_reviewer,
            "requeued_at": requeued_at.isoformat(),
            "sampled_failed_request_count": len(rows),
            "retry_requeue_ready_truncated": len(sampled_rows) > request_limit,
            "retry_requeued_count": len(requeued_requests),
            "skipped_request_count": len(refused_request_profiles),
            "retry_status_counts": dict(sorted(retry_status_counts.items())),
            "retry_policy": retry_policy,
            "requeued_requests": requeued_requests,
            "refused_request_profiles": refused_request_profiles,
            "execution_policy": execution_policy,
            "limitations": [
                "bounded_retry_requeue_ready",
                "skip_locked_failed_scan",
                "failed_request_only",
                "retry_ready_only",
                "claim_count_preserved",
                "not_background_retry_worker",
                "not_bulk_redrive",
                "not_request_claim",
                "not_worker_lease",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_cursor_advancement",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "raw_script_source_not_returned",
                "claim_token_hash_not_returned",
            ],
        }
        if automation_kind_filter is not None:
            result["automation_kind_filter"] = automation_kind_filter
            execution_policy["automation_kind_filter"] = automation_kind_filter
        return result

    def claim_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
        claim_now = now or datetime.now(timezone.utc)
        claim_expires_at = claim_now + timedelta(seconds=timeout_seconds)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _generated_crawler_automation_claim_response(
                row=None,
                claim_status="not_found",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                claim_expires_at=claim_expires_at,
            )
        if _optional_str(getattr(row, "request_status", None)) != "pending":
            return _generated_crawler_automation_claim_response(
                row=row,
                claim_status="not_claimable",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                claim_token=None,
                claim_token_hash_prefix=_optional_str(getattr(row, "claim_token_hash_prefix", None)),
                claimed_at=getattr(row, "claimed_at", None) or claim_now,
                claim_expires_at=getattr(row, "claim_expires_at", None) or claim_expires_at,
            )

        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        claim_token_hash_prefix = claim_token_hash[:16]
        claim_count = (_int_summary_value(getattr(row, "claim_count", None)) or 0) + 1
        row.request_status = "claimed"
        row.claimed_by_worker = normalized_worker_id
        row.claimed_at = claim_now
        row.claim_expires_at = claim_expires_at
        row.claim_token_hash = claim_token_hash
        row.claim_token_hash_prefix = claim_token_hash_prefix
        row.claim_count = claim_count
        row.claim_json = {
            "profile": "temporal-sqs-inspired-generated-crawler-automation-request-claim-metadata-v1",
            "worker_id": normalized_worker_id,
            "claimed_at": claim_now.isoformat(),
            "claim_expires_at": claim_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": claim_count,
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_claim_response(
            row=row,
            claim_status="claimed",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash_prefix,
            claimed_at=claim_now,
            claim_expires_at=claim_expires_at,
        )

    def claim_next_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        worker_id: str,
        automation_kind: str | None = None,
        automation_status: str | None = None,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        automation_status_filter = _optional_generated_crawler_automation_status(automation_status)
        timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
        claim_now = now or datetime.now(timezone.utc)
        claim_expires_at = claim_now + timedelta(seconds=timeout_seconds)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "pending"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        if automation_status_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_status == automation_status_filter)
        rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .all()
        )
        row = rows[0] if rows else None
        if row is None:
            return _generated_crawler_automation_claim_next_response(
                row=None,
                claim_next_result="no_pending_request",
                worker_id=normalized_worker_id,
                automation_kind_filter=automation_kind_filter,
                automation_status_filter=automation_status_filter,
                visibility_timeout_seconds=timeout_seconds,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                claim_expires_at=claim_expires_at,
            )

        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        claim_token_hash_prefix = claim_token_hash[:16]
        claim_count = (_int_summary_value(getattr(row, "claim_count", None)) or 0) + 1
        row.request_status = "claimed"
        row.claimed_by_worker = normalized_worker_id
        row.claimed_at = claim_now
        row.claim_expires_at = claim_expires_at
        row.claim_token_hash = claim_token_hash
        row.claim_token_hash_prefix = claim_token_hash_prefix
        row.claim_count = claim_count
        row.claim_json = {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-metadata-v1",
            "worker_id": normalized_worker_id,
            "claimed_at": claim_now.isoformat(),
            "claim_expires_at": claim_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": claim_count,
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_claim_next_response(
            row=row,
            claim_next_result="claimed",
            worker_id=normalized_worker_id,
            automation_kind_filter=automation_kind_filter,
            automation_status_filter=automation_status_filter,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash_prefix,
            claimed_at=claim_now,
            claim_expires_at=claim_expires_at,
        )

    def preview_next_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        automation_kind: str | None = None,
    ) -> dict[str, object]:
        automation_kind_filter = _optional_generated_crawler_automation_kind(automation_kind)
        query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.request_status == "pending"
        )
        if automation_kind_filter is not None:
            query = query.filter(GeneratedCrawlerAutomationRequest.automation_kind == automation_kind_filter)
        rows = (
            query.order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .limit(1)
            .all()
        )
        row = rows[0] if rows else None
        return _generated_crawler_automation_claim_next_preview_response(
            row=row,
            automation_kind_filter=automation_kind_filter,
        )

    def heartbeat_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        worker_id: str,
        claim_token: str,
        worker_stage: str,
        progress_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        normalized_claim_token = _required_claim_token(claim_token)
        normalized_worker_stage = _required_generated_crawler_worker_stage(worker_stage)
        heartbeat_at = now or datetime.now(timezone.utc)
        compact_progress = _compact_generated_crawler_completion_summary(progress_summary)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _generated_crawler_automation_heartbeat_response(
                row=None,
                heartbeat_result="not_found",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                claim_token_hash_prefix=None,
                progress_summary=compact_progress,
            )

        claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        if _optional_str(getattr(row, "request_status", None)) != "claimed":
            return _generated_crawler_automation_heartbeat_response(
                row=row,
                heartbeat_result="not_heartbeatable",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
                progress_summary=compact_progress,
            )
        if _optional_str(getattr(row, "claimed_by_worker", None)) != normalized_worker_id:
            return _generated_crawler_automation_heartbeat_response(
                row=row,
                heartbeat_result="worker_mismatch",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
                progress_summary=compact_progress,
            )
        if _generated_crawler_claim_expired(getattr(row, "claim_expires_at", None), heartbeat_at):
            return _generated_crawler_automation_heartbeat_response(
                row=row,
                heartbeat_result="claim_expired",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
                progress_summary=compact_progress,
            )
        expected_claim_token_hash = _optional_str(getattr(row, "claim_token_hash", None))
        submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
        if expected_claim_token_hash is None or not secrets.compare_digest(
            submitted_claim_token_hash,
            expected_claim_token_hash,
        ):
            return _generated_crawler_automation_heartbeat_response(
                row=row,
                heartbeat_result="claim_token_mismatch",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
                progress_summary={},
            )

        row.claim_json = {
            "profile": "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-metadata-v1",
            "worker_id": normalized_worker_id,
            "worker_stage": normalized_worker_stage,
            "heartbeat_at": heartbeat_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": _int_summary_value(getattr(row, "claim_count", None)) or 0,
            "previous_claim": _generated_crawler_previous_claim_metadata(row),
            "progress_summary": compact_progress,
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_heartbeat_response(
            row=row,
            heartbeat_result="recorded",
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_at=heartbeat_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
            progress_summary=compact_progress,
        )

    def complete_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        worker_id: str,
        claim_token: str,
        completion_status: str,
        completion_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        normalized_claim_token = _required_claim_token(claim_token)
        normalized_completion_status = _required_generated_crawler_completion_status(completion_status)
        completed_at = now or datetime.now(timezone.utc)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _generated_crawler_automation_completion_response(
                row=None,
                completion_result="not_found",
                worker_id=normalized_worker_id,
                completion_status=None,
                completed_at=completed_at,
                claim_token_hash_prefix=None,
            )

        claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        if _optional_str(getattr(row, "request_status", None)) != "claimed":
            return _generated_crawler_automation_completion_response(
                row=row,
                completion_result="not_completable",
                worker_id=normalized_worker_id,
                completion_status=None,
                completed_at=completed_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if _optional_str(getattr(row, "claimed_by_worker", None)) != normalized_worker_id:
            return _generated_crawler_automation_completion_response(
                row=row,
                completion_result="worker_mismatch",
                worker_id=normalized_worker_id,
                completion_status=None,
                completed_at=completed_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if _generated_crawler_claim_expired(getattr(row, "claim_expires_at", None), completed_at):
            return _generated_crawler_automation_completion_response(
                row=row,
                completion_result="claim_expired",
                worker_id=normalized_worker_id,
                completion_status=None,
                completed_at=completed_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        expected_claim_token_hash = _optional_str(getattr(row, "claim_token_hash", None))
        submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
        if expected_claim_token_hash is None or not secrets.compare_digest(
            submitted_claim_token_hash,
            expected_claim_token_hash,
        ):
            return _generated_crawler_automation_completion_response(
                row=row,
                completion_result="claim_token_mismatch",
                worker_id=normalized_worker_id,
                completion_status=None,
                completed_at=completed_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )

        row.request_status = normalized_completion_status
        row.completed_at = completed_at
        row.completion_status = normalized_completion_status
        row.completion_json = {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "worker_id": normalized_worker_id,
            "completion_status": normalized_completion_status,
            "completed_at": completed_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": _int_summary_value(getattr(row, "claim_count", None)) or 0,
            "summary": _compact_generated_crawler_completion_summary(completion_summary),
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_completion_response(
            row=row,
            completion_result=normalized_completion_status,
            worker_id=normalized_worker_id,
            completion_status=normalized_completion_status,
            completed_at=completed_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    def renew_generated_crawler_automation_request(
        self,
        db: Session,
        *,
        request_id: int,
        worker_id: str,
        claim_token: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        normalized_claim_token = _required_claim_token(claim_token)
        timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
        renewed_at = now or datetime.now(timezone.utc)
        renewed_claim_expires_at = renewed_at + timedelta(seconds=timeout_seconds)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == int(request_id))
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _generated_crawler_automation_renewal_response(
                row=None,
                renewal_result="not_found",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                claim_expires_at=renewed_claim_expires_at,
                claim_token_hash_prefix=None,
            )

        claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        current_claim_expires_at = getattr(row, "claim_expires_at", None)
        if _optional_str(getattr(row, "request_status", None)) != "claimed":
            return _generated_crawler_automation_renewal_response(
                row=row,
                renewal_result="not_renewable",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                claim_expires_at=current_claim_expires_at
                if isinstance(current_claim_expires_at, datetime)
                else renewed_claim_expires_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if _optional_str(getattr(row, "claimed_by_worker", None)) != normalized_worker_id:
            return _generated_crawler_automation_renewal_response(
                row=row,
                renewal_result="worker_mismatch",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                claim_expires_at=current_claim_expires_at
                if isinstance(current_claim_expires_at, datetime)
                else renewed_claim_expires_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if _generated_crawler_claim_expired(current_claim_expires_at, renewed_at):
            return _generated_crawler_automation_renewal_response(
                row=row,
                renewal_result="claim_expired",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                claim_expires_at=current_claim_expires_at
                if isinstance(current_claim_expires_at, datetime)
                else renewed_claim_expires_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        expected_claim_token_hash = _optional_str(getattr(row, "claim_token_hash", None))
        submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
        if expected_claim_token_hash is None or not secrets.compare_digest(
            submitted_claim_token_hash,
            expected_claim_token_hash,
        ):
            return _generated_crawler_automation_renewal_response(
                row=row,
                renewal_result="claim_token_mismatch",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                claim_expires_at=current_claim_expires_at
                if isinstance(current_claim_expires_at, datetime)
                else renewed_claim_expires_at,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )

        previous_claim = _generated_crawler_previous_claim_metadata(row)
        row.claim_expires_at = renewed_claim_expires_at
        row.claim_json = {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-metadata-v1",
            "worker_id": normalized_worker_id,
            "renewed_at": renewed_at.isoformat(),
            "previous_claim": previous_claim,
            "claim_expires_at": renewed_claim_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": _int_summary_value(getattr(row, "claim_count", None)) or 0,
            "execution_policy": {"launch_crawler": False},
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _generated_crawler_automation_renewal_response(
            row=row,
            renewal_result="renewed",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            renewed_at=renewed_at,
            claim_expires_at=renewed_claim_expires_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    def reclaim_stale_generated_crawler_automation_requests(
        self,
        db: Session,
        *,
        limit: int = 20,
        max_stalled_count: int = 3,
        now: datetime | None = None,
    ) -> dict[str, object]:
        reclaim_limit = min(max(int(limit), 1), 100)
        stalled_limit = _bounded_generated_crawler_max_stalled_count(max_stalled_count)
        reclaimed_at = now or datetime.now(timezone.utc)
        sampled_rows = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.request_status == "claimed")
            .filter(GeneratedCrawlerAutomationRequest.claim_expires_at < reclaimed_at)
            .order_by(
                GeneratedCrawlerAutomationRequest.claim_expires_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(reclaim_limit + 1)
            .all()
        )
        rows = sampled_rows[:reclaim_limit]
        request_summaries: list[dict[str, object]] = []
        reclaimed_request_count = 0
        dead_lettered_request_count = 0
        for row in rows:
            previous_claim = _generated_crawler_previous_claim_metadata(row)
            claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
            dead_letter_claim = claim_count >= stalled_limit
            row.request_status = "failed" if dead_letter_claim else "pending"
            row.claimed_by_worker = None
            row.claimed_at = None
            row.claim_expires_at = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.claim_json = {
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-metadata-v1",
                "reclaimed_at": reclaimed_at.isoformat(),
                "previous_claim": previous_claim,
                "reclaim_action": "dead_letter_failed" if dead_letter_claim else "requeue_pending",
                "max_stalled_count": stalled_limit,
                "execution_policy": {"launch_crawler": False},
            }
            if dead_letter_claim:
                row.completed_at = reclaimed_at
                row.completion_status = "failed"
                row.completion_json = {
                    "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                    "completion_status": "failed",
                    "completed_at": reclaimed_at.isoformat(),
                    "failure_reason": "max_stalled_count_exceeded",
                    "max_stalled_count": stalled_limit,
                    "claim_count": claim_count,
                    "previous_claim": previous_claim,
                    "execution_policy": {"launch_crawler": False},
                }
                dead_lettered_request_count += 1
            else:
                reclaimed_request_count += 1
            request_summaries.append(
                _serialize_generated_crawler_automation_request(
                    row,
                    request_status="failed" if dead_letter_claim else "pending",
                    include_requested_at=True,
                    include_claim_metadata=True,
                    include_completion_metadata=True,
                )
            )
        if rows:
            commit = getattr(db, "commit", None)
            if callable(commit):
                commit()
        return {
            "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_STALE_RECLAIM_PROFILE,
            "source": "generated_crawler_automation_requests",
            "reclaim_limit": reclaim_limit,
            "max_stalled_count": stalled_limit,
            "reclaimed_request_count": reclaimed_request_count,
            "dead_lettered_request_count": dead_lettered_request_count,
            "expired_claim_count": len(rows),
            "reclaim_truncated": len(sampled_rows) > reclaim_limit,
            "requests": request_summaries,
            "execution_policy": {
                "launch_crawler": False,
                "stale_claim_reclaim_only": True,
                "dead_letter_on_max_stalled": True,
            },
            "limitations": [
                "bounded_reclaim",
                "stale_claim_reclaim_only",
                "max_stalled_policy",
                "not_background_reclaim_scheduler",
                "not_claim_renewal",
                "not_worker_heartbeat",
                "not_crawler_execution",
                "not_schedule_daemon",
                "not_workflow_runtime",
                "not_cursor_advancement",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_script_source_not_returned",
            ],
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

    def _with_input_run_window(
        self,
        payload: dict[str, object],
        *,
        limit: int,
        truncated: bool,
    ) -> dict[str, object]:
        payload["input_run_limit"] = limit
        payload["input_run_truncated"] = truncated
        return payload

    def get_generated_script_run(self, db: Session, run_id: int) -> dict[str, object] | None:
        row = db.query(GeneratedScriptRun).filter(GeneratedScriptRun.id == run_id).one_or_none()
        if row is None:
            return None
        benchmarks = (
            db.query(GeneratedScriptRunBenchmark)
            .filter(GeneratedScriptRunBenchmark.run_id == run_id)
            .order_by(GeneratedScriptRunBenchmark.trial_index.asc(), GeneratedScriptRunBenchmark.id.asc())
            .all()
        )
        prompts = (
            db.query(GeneratedScriptRunPrompt)
            .filter(GeneratedScriptRunPrompt.run_id == run_id)
            .order_by(GeneratedScriptRunPrompt.stage.asc(), GeneratedScriptRunPrompt.id.asc())
            .all()
        )
        return serialize_generated_script_run(row, benchmarks=benchmarks, prompts=prompts)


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


def _validation_outcome_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    trial_count = 0
    validated_trial_count = 0
    expectation_count = 0
    passed_expectation_count = 0
    failed_expectation_count = 0
    quality_gate_status_counts: dict[str, int] = {}
    acceptance_status_counts: dict[str, int] = {}
    failed_quality_metric_counts: dict[str, int] = {}
    failed_quality_metric_total_count_lower_bound = 0
    failed_quality_metric_profile_input_truncated = False
    failed_schema_field_counts: dict[str, int] = {}
    failed_schema_field_total_count_lower_bound = 0
    failed_schema_field_profile_input_truncated = False
    repair_target_counts: dict[str, int] = {}
    repair_target_total_count_lower_bound = 0
    repair_target_profile_input_truncated = False

    for run_summary in run_summaries:
        summary = run_summary.get("validation_outcome_summary")
        if not isinstance(summary, dict):
            continue
        profiled_run_count += 1
        trial_count += _int_summary_value(summary.get("trial_count")) or 0
        validated_trial_count += _int_summary_value(summary.get("validated_trial_count")) or 0
        expectation_count += _int_summary_value(summary.get("expectation_count")) or 0
        passed_expectation_count += _int_summary_value(summary.get("passed_expectation_count")) or 0
        failed_expectation_count += _int_summary_value(summary.get("failed_expectation_count")) or 0
        _increment_profile_counter(quality_gate_status_counts, summary.get("quality_gate_status"))
        _increment_profile_counter(acceptance_status_counts, summary.get("acceptance_status"))
        _increment_profile_counter_for_each(failed_quality_metric_counts, summary.get("failed_quality_metrics"))
        failed_quality_metric_total_count = _int_summary_value(summary.get("failed_quality_metric_total_count"))
        if failed_quality_metric_total_count is not None:
            failed_quality_metric_total_count_lower_bound = max(
                failed_quality_metric_total_count_lower_bound,
                failed_quality_metric_total_count,
            )
        if summary.get("failed_quality_metric_truncated") is True:
            failed_quality_metric_profile_input_truncated = True
        _increment_profile_counter_for_each(failed_schema_field_counts, summary.get("failed_schema_fields"))
        failed_schema_field_total_count = _int_summary_value(summary.get("failed_schema_field_total_count"))
        if failed_schema_field_total_count is not None:
            failed_schema_field_total_count_lower_bound = max(
                failed_schema_field_total_count_lower_bound,
                failed_schema_field_total_count,
            )
        if summary.get("failed_schema_field_truncated") is True:
            failed_schema_field_profile_input_truncated = True
        _increment_profile_counter_for_each(repair_target_counts, summary.get("repair_targets"))
        repair_target_total_count = _int_summary_value(summary.get("repair_target_total_count"))
        if repair_target_total_count is not None:
            repair_target_total_count_lower_bound = max(
                repair_target_total_count_lower_bound,
                repair_target_total_count,
            )
        if summary.get("repair_target_truncated") is True:
            repair_target_profile_input_truncated = True

    input_run_count = len(run_summaries)
    failed_quality_metric_profiles = _profile_counter_items(
        failed_quality_metric_counts,
        label="metric",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_quality_metric_profile_total_count = max(
        len(failed_quality_metric_counts),
        failed_quality_metric_total_count_lower_bound,
    )
    failed_quality_metric_profile_truncated = (
        failed_quality_metric_profile_input_truncated
        or len(failed_quality_metric_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    failed_schema_field_profiles = _profile_counter_items(
        failed_schema_field_counts,
        label="field",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_schema_field_profile_total_count = max(
        len(failed_schema_field_counts),
        failed_schema_field_total_count_lower_bound,
    )
    failed_schema_field_profile_truncated = (
        failed_schema_field_profile_input_truncated
        or len(failed_schema_field_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    repair_target_profiles = _profile_counter_items(
        repair_target_counts,
        label="target",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    repair_target_profile_total_count = max(
        len(repair_target_counts),
        repair_target_total_count_lower_bound,
    )
    repair_target_profile_truncated = (
        repair_target_profile_input_truncated
        or len(repair_target_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    return {
        "profile": VALIDATION_OUTCOME_SCORECARD_PROFILE,
        "source": "generated_script_runs.validation_outcome_summary",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "trial_count": trial_count,
        "validated_trial_count": validated_trial_count,
        "expectation_count": expectation_count,
        "passed_expectation_count": passed_expectation_count,
        "failed_expectation_count": failed_expectation_count,
        "pass_rate": round(passed_expectation_count / expectation_count, 2) if expectation_count else 0.0,
        "quality_gate_status_counts": dict(sorted(quality_gate_status_counts.items())),
        "acceptance_status_counts": dict(sorted(acceptance_status_counts.items())),
        "failed_quality_metric_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metric_profile_count": len(failed_quality_metric_profiles),
        "failed_quality_metric_profile_total_count": failed_quality_metric_profile_total_count,
        "failed_quality_metric_profile_truncated": failed_quality_metric_profile_truncated,
        "failed_quality_metric_profiles": failed_quality_metric_profiles,
        "failed_schema_field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_field_profile_count": len(failed_schema_field_profiles),
        "failed_schema_field_profile_total_count": failed_schema_field_profile_total_count,
        "failed_schema_field_profile_truncated": failed_schema_field_profile_truncated,
        "failed_schema_field_profiles": failed_schema_field_profiles,
        "repair_target_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_target_profile_count": len(repair_target_profiles),
        "repair_target_profile_total_count": repair_target_profile_total_count,
        "repair_target_profile_truncated": repair_target_profile_truncated,
        "repair_target_profiles": repair_target_profiles,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_script_promotion",
            "not_drift_detector",
        ],
    }


def _saved_information_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    trial_count = 0
    successful_trial_count = 0
    result_with_structured_fields_count = 0
    saved_record_count = 0
    structured_field_count = 0
    readability_signal_count = 0
    probably_readable_count = 0
    low_noise_readable_count = 0
    useful_text_digest_count = 0
    unique_useful_text_digest_count = 0
    near_duplicate_fingerprint_count = 0
    near_duplicate_storage_skip_advisory_run_count = 0
    near_duplicate_storage_skip_candidate_count = 0
    near_duplicate_storage_skip_cluster_count = 0
    record_identity_profiled_run_count = 0
    record_identity_digest_count = 0
    field_counts: dict[str, int] = {}
    field_total_count_lower_bound = 0
    field_profile_input_truncated = False
    failed_quality_metric_counts: dict[str, int] = {}
    failed_quality_metric_total_count_lower_bound = 0
    failed_quality_metric_profile_input_truncated = False
    failed_schema_field_counts: dict[str, int] = {}
    failed_schema_field_total_count_lower_bound = 0
    failed_schema_field_profile_input_truncated = False

    for run_summary in run_summaries:
        summary = run_summary.get("saved_information_summary")
        if not isinstance(summary, dict):
            continue
        profiled_run_count += 1
        trial_count += _int_summary_value(summary.get("trial_count")) or 0
        successful_trial_count += _int_summary_value(summary.get("successful_trial_count")) or 0
        result_with_structured_fields_count += _int_summary_value(
            summary.get("result_with_structured_fields_count")
        ) or 0
        saved_record_count += _int_summary_value(summary.get("saved_record_count")) or 0
        structured_field_count += _int_summary_value(summary.get("structured_field_count")) or 0
        readability_signal_count += _int_summary_value(summary.get("readability_signal_count")) or 0
        probably_readable_count += _int_summary_value(summary.get("probably_readable_count")) or 0
        low_noise_readable_count += _int_summary_value(summary.get("low_noise_readable_count")) or 0
        useful_text_digest_count += _int_summary_value(summary.get("useful_text_digest_count")) or 0
        unique_useful_text_digest_count += _int_summary_value(summary.get("unique_useful_text_digest_count")) or 0
        near_duplicate_fingerprint_count += _int_summary_value(summary.get("near_duplicate_fingerprint_count")) or 0
        advisory = summary.get("near_duplicate_storage_skip_advisory")
        if isinstance(advisory, dict):
            candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
            cluster_count = _int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0
            if candidate_count > 0 or cluster_count > 0:
                near_duplicate_storage_skip_advisory_run_count += 1
                near_duplicate_storage_skip_candidate_count += candidate_count
                near_duplicate_storage_skip_cluster_count += cluster_count
        _increment_profile_counter_for_each(field_counts, summary.get("fields"))
        field_total_count = _int_summary_value(summary.get("field_total_count"))
        if field_total_count is not None:
            field_total_count_lower_bound = max(field_total_count_lower_bound, field_total_count)
        if summary.get("field_truncated") is True:
            field_profile_input_truncated = True
        _increment_profile_counter_for_each(failed_quality_metric_counts, summary.get("failed_quality_metrics"))
        failed_quality_metric_total_count = _int_summary_value(summary.get("failed_quality_metric_total_count"))
        if failed_quality_metric_total_count is not None:
            failed_quality_metric_total_count_lower_bound = max(
                failed_quality_metric_total_count_lower_bound,
                failed_quality_metric_total_count,
            )
        if summary.get("failed_quality_metric_truncated") is True:
            failed_quality_metric_profile_input_truncated = True
        _increment_profile_counter_for_each(failed_schema_field_counts, summary.get("failed_schema_fields"))
        failed_schema_field_total_count = _int_summary_value(summary.get("failed_schema_field_total_count"))
        if failed_schema_field_total_count is not None:
            failed_schema_field_total_count_lower_bound = max(
                failed_schema_field_total_count_lower_bound,
                failed_schema_field_total_count,
            )
        if summary.get("failed_schema_field_truncated") is True:
            failed_schema_field_profile_input_truncated = True

        record_identity = summary.get("record_identity_evidence")
        if not isinstance(record_identity, dict):
            continue
        identity_digest_count = _int_summary_value(record_identity.get("identity_digest_count")) or 0
        if identity_digest_count:
            record_identity_profiled_run_count += 1
            record_identity_digest_count += identity_digest_count

    input_run_count = len(run_summaries)
    saved_information_observation_count = result_with_structured_fields_count + saved_record_count
    field_profiles = _profile_counter_items(field_counts, label="field")[:SCORECARD_PROFILE_ITEM_LIMIT]
    field_profile_total_count = max(len(field_counts), field_total_count_lower_bound)
    field_profile_truncated = field_profile_input_truncated or len(field_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    failed_quality_metric_profiles = _profile_counter_items(
        failed_quality_metric_counts,
        label="metric",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_quality_metric_profile_total_count = max(
        len(failed_quality_metric_counts),
        failed_quality_metric_total_count_lower_bound,
    )
    failed_quality_metric_profile_truncated = (
        failed_quality_metric_profile_input_truncated
        or len(failed_quality_metric_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    failed_schema_field_profiles = _profile_counter_items(
        failed_schema_field_counts,
        label="field",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_schema_field_profile_total_count = max(
        len(failed_schema_field_counts),
        failed_schema_field_total_count_lower_bound,
    )
    failed_schema_field_profile_truncated = (
        failed_schema_field_profile_input_truncated
        or len(failed_schema_field_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    return {
        "profile": SAVED_INFORMATION_SCORECARD_PROFILE,
        "source": "generated_script_runs.saved_information_summary",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "trial_count": trial_count,
        "successful_trial_count": successful_trial_count,
        "result_with_structured_fields_count": result_with_structured_fields_count,
        "saved_record_count": saved_record_count,
        "structured_field_count": structured_field_count,
        "readability_signal_count": readability_signal_count,
        "probably_readable_count": probably_readable_count,
        "low_noise_readable_count": low_noise_readable_count,
        "useful_text_digest_count": useful_text_digest_count,
        "unique_useful_text_digest_count": unique_useful_text_digest_count,
        "near_duplicate_fingerprint_count": near_duplicate_fingerprint_count,
        "near_duplicate_storage_skip_advisory_run_count": near_duplicate_storage_skip_advisory_run_count,
        "near_duplicate_storage_skip_candidate_count": near_duplicate_storage_skip_candidate_count,
        "near_duplicate_storage_skip_cluster_count": near_duplicate_storage_skip_cluster_count,
        "record_identity_profiled_run_count": record_identity_profiled_run_count,
        "record_identity_digest_count": record_identity_digest_count,
        "saved_information_hit_rate": round(
            min(saved_information_observation_count, trial_count) / trial_count,
            2,
        )
        if trial_count
        else 0.0,
        "low_noise_readable_rate": round(low_noise_readable_count / readability_signal_count, 2)
        if readability_signal_count
        else 0.0,
        "field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profile_count": len(field_profiles),
        "field_profile_total_count": field_profile_total_count,
        "field_profile_truncated": field_profile_truncated,
        "field_profiles": field_profiles,
        "failed_quality_metric_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metric_profile_count": len(failed_quality_metric_profiles),
        "failed_quality_metric_profile_total_count": failed_quality_metric_profile_total_count,
        "failed_quality_metric_profile_truncated": failed_quality_metric_profile_truncated,
        "failed_quality_metric_profiles": failed_quality_metric_profiles,
        "failed_schema_field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_field_profile_count": len(failed_schema_field_profiles),
        "failed_schema_field_profile_total_count": failed_schema_field_profile_total_count,
        "failed_schema_field_profile_truncated": failed_schema_field_profile_truncated,
        "failed_schema_field_profiles": failed_schema_field_profiles,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_text_store",
            "not_element_store",
            "not_entity_resolution",
            "not_auto_script_promotion",
        ],
    }


def _generated_usefulness_pressure_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    pressure_signal_counts: dict[str, int] = {}
    recommended_action_counts: dict[str, int] = {}
    run_profiles: list[dict[str, object]] = []

    for run_summary in run_summaries:
        summary = run_summary.get("saved_information_summary")
        run_id = _int_summary_value(run_summary.get("id"))
        script_id = _int_summary_value(run_summary.get("script_id"))
        if not isinstance(summary, dict) or run_id is None or script_id is None:
            continue
        profiled_run_count += 1

        trial_count = _int_summary_value(summary.get("trial_count")) or 0
        result_with_structured_fields_count = _int_summary_value(
            summary.get("result_with_structured_fields_count")
        ) or 0
        saved_record_count = _int_summary_value(summary.get("saved_record_count")) or 0
        saved_observation_count = min(
            trial_count,
            result_with_structured_fields_count + saved_record_count,
        )
        saved_information_hit_rate = round(saved_observation_count / trial_count, 2) if trial_count else 0.0

        readability_signal_count = _int_summary_value(summary.get("readability_signal_count")) or 0
        low_noise_readable_count = _int_summary_value(summary.get("low_noise_readable_count")) or 0
        low_noise_readable_rate = (
            round(low_noise_readable_count / readability_signal_count, 2) if readability_signal_count else 0.0
        )
        template_noise_ratio_max = _float_payload_value(summary.get("template_noise_ratio_max"))

        useful_text_digest_count = _int_summary_value(summary.get("useful_text_digest_count")) or 0
        unique_useful_text_digest_count = _int_summary_value(summary.get("unique_useful_text_digest_count")) or 0
        useful_text_uniqueness_rate = (
            round(unique_useful_text_digest_count / useful_text_digest_count, 2)
            if useful_text_digest_count
            else 0.0
        )

        failed_quality_metric_count = _int_summary_value(summary.get("failed_quality_metric_total_count"))
        if failed_quality_metric_count is None:
            failed_quality_metric_count = _profile_value_count(summary.get("failed_quality_metrics"))
        failed_schema_field_count = _int_summary_value(summary.get("failed_schema_field_total_count"))
        if failed_schema_field_count is None:
            failed_schema_field_count = _profile_value_count(summary.get("failed_schema_fields"))
        schema_field_expectation_failed_count = (
            _int_summary_value(summary.get("schema_field_expectation_failed_count")) or 0
        )
        provenance_failure_count = _int_summary_value(summary.get("provenance_failure_count")) or 0
        confidence_failure_count = _int_summary_value(summary.get("confidence_failure_count")) or 0

        advisory = summary.get("near_duplicate_storage_skip_advisory")
        near_duplicate_candidate_count = 0
        near_duplicate_cluster_count = 0
        if isinstance(advisory, dict):
            near_duplicate_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
            near_duplicate_cluster_count = _int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0

        failed_quality_metrics = summary.get("failed_quality_metrics")
        template_noise_metric_failed = isinstance(failed_quality_metrics, list) and any(
            _optional_str(value) == "max_template_noise_ratio" for value in failed_quality_metrics
        )
        signals: list[str] = []
        if (
            failed_schema_field_count > 0
            or schema_field_expectation_failed_count > 0
            or provenance_failure_count > 0
            or confidence_failure_count > 0
        ):
            signals.append("field_grounding_gap")
        if (
            (readability_signal_count > 0 and low_noise_readable_rate < 0.5)
            or (template_noise_ratio_max is not None and template_noise_ratio_max > 0.25)
            or template_noise_metric_failed
        ):
            signals.append("template_noise_pressure")
        if trial_count > 0 and saved_information_hit_rate < 0.8:
            signals.append("saved_information_gap")
        if near_duplicate_candidate_count > 0:
            signals.append("near_duplicate_pressure")
        if useful_text_digest_count > 1 and useful_text_uniqueness_rate < 0.75:
            signals.append("low_useful_text_diversity")

        for signal in signals:
            pressure_signal_counts[signal] = pressure_signal_counts.get(signal, 0) + 1
        recommended_action = _generated_usefulness_pressure_action(signals)
        recommended_action_counts[recommended_action] = recommended_action_counts.get(recommended_action, 0) + 1
        pressure_score = round(
            sum(GENERATED_USEFULNESS_PRESSURE_SIGNAL_WEIGHTS.get(signal, 0.0) for signal in signals),
            3,
        )
        run_profiles.append(
            {
                "run_id": run_id,
                "script_id": script_id,
                "acceptance_status": _generated_quality_acceptance_status(run_summary),
                "pressure_score": pressure_score,
                "pressure_signals": signals,
                "recommended_action": recommended_action,
                "trial_count": trial_count,
                "saved_information_hit_rate": saved_information_hit_rate,
                "low_noise_readable_rate": low_noise_readable_rate,
                "template_noise_ratio_max": template_noise_ratio_max,
                "useful_text_digest_count": useful_text_digest_count,
                "unique_useful_text_digest_count": unique_useful_text_digest_count,
                "useful_text_uniqueness_rate": useful_text_uniqueness_rate,
                "near_duplicate_candidate_count": near_duplicate_candidate_count,
                "near_duplicate_cluster_count": near_duplicate_cluster_count,
                "failed_quality_metric_count": failed_quality_metric_count,
                "failed_schema_field_count": failed_schema_field_count,
                "provenance_failure_count": provenance_failure_count,
                "confidence_failure_count": confidence_failure_count,
            }
        )

    run_profiles.sort(
        key=lambda item: (
            -float(item["pressure_score"]),
            -int(item["run_id"]),
        )
    )
    run_profile_preview = run_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": GENERATED_USEFULNESS_PRESSURE_PROFILE,
        "source": "generated_script_runs.saved_information_summary_and_validation_evidence",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": len(run_summaries) - profiled_run_count,
        "pressure_run_count": sum(1 for profile in run_profiles if profile["pressure_score"] > 0),
        "pressure_signal_counts": dict(sorted(pressure_signal_counts.items())),
        "recommended_action_counts": dict(sorted(recommended_action_counts.items())),
        "run_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profile_count": len(run_profile_preview),
        "run_profile_total_count": len(run_profiles),
        "run_profile_truncated": len(run_profiles) > SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profiles": run_profile_preview,
        "usefulness_policy": {
            "grounding_reference": "langextract_source_grounded_extractions",
            "low_noise_template_noise_ratio_max": 0.25,
            "minimum_saved_information_hit_rate": 0.8,
            "minimum_low_noise_readable_rate": 0.5,
            "minimum_useful_text_uniqueness_rate": 0.75,
            "raw_text_persisted": False,
            "raw_field_values_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_raw_text_store",
            "not_source_span_store",
            "not_storage_skip_decision",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_usefulness_pressure_action(signals: list[str]) -> str:
    if "field_grounding_gap" in signals:
        return "add_or_repair_field_grounding"
    if "template_noise_pressure" in signals:
        return "tighten_save_policy_template_noise"
    if "saved_information_gap" in signals:
        return "improve_saved_information_capture"
    if "near_duplicate_pressure" in signals:
        return "tighten_near_duplicate_storage_skip_policy"
    if "low_useful_text_diversity" in signals:
        return "review_useful_text_diversity"
    return "monitor"


def _generated_content_near_duplicate_signature_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    signature_ready_run_count = 0
    useful_text_digest_count = 0
    unique_useful_text_digest_count = 0
    near_duplicate_candidate_count = 0
    near_duplicate_cluster_count = 0
    readiness_counts: dict[str, int] = {}
    run_profiles: list[dict[str, object]] = []

    for run_summary in run_summaries:
        summary = run_summary.get("saved_information_summary")
        run_id = _int_summary_value(run_summary.get("id"))
        script_id = _int_summary_value(run_summary.get("script_id"))
        if not isinstance(summary, dict) or run_id is None or script_id is None:
            continue
        profiled_run_count += 1
        run_useful_text_digest_count = _int_summary_value(summary.get("useful_text_digest_count")) or 0
        run_unique_useful_text_digest_count = _int_summary_value(summary.get("unique_useful_text_digest_count")) or 0
        run_near_duplicate_fingerprint_count = _int_summary_value(summary.get("near_duplicate_fingerprint_count")) or 0
        run_readability_signal_count = _int_summary_value(summary.get("readability_signal_count")) or 0
        run_low_noise_readable_count = _int_summary_value(summary.get("low_noise_readable_count")) or 0
        run_trial_count = _int_summary_value(summary.get("trial_count")) or 0
        run_saved_record_count = _int_summary_value(summary.get("saved_record_count")) or 0
        run_structured_field_result_count = _int_summary_value(
            summary.get("result_with_structured_fields_count")
        ) or 0
        run_saved_observation_count = min(run_trial_count, run_saved_record_count + run_structured_field_result_count)
        run_saved_information_hit_rate = (
            round(run_saved_observation_count / run_trial_count, 2) if run_trial_count else 0.0
        )
        run_low_noise_readable_rate = (
            round(run_low_noise_readable_count / run_readability_signal_count, 2)
            if run_readability_signal_count
            else 0.0
        )
        run_uniqueness_rate = (
            round(run_unique_useful_text_digest_count / run_useful_text_digest_count, 2)
            if run_useful_text_digest_count
            else 0.0
        )
        advisory = summary.get("near_duplicate_storage_skip_advisory")
        run_candidate_count = 0
        run_cluster_count = 0
        if isinstance(advisory, dict):
            run_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
            run_cluster_count = _int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0

        useful_text_digest_count += run_useful_text_digest_count
        unique_useful_text_digest_count += run_unique_useful_text_digest_count
        near_duplicate_candidate_count += run_candidate_count
        near_duplicate_cluster_count += run_cluster_count
        readiness_status = _near_duplicate_signature_readiness_status(
            useful_text_digest_count=run_useful_text_digest_count,
            readability_signal_count=run_readability_signal_count,
            low_noise_readable_rate=run_low_noise_readable_rate,
            saved_information_hit_rate=run_saved_information_hit_rate,
        )
        readiness_counts[readiness_status] = readiness_counts.get(readiness_status, 0) + 1
        if readiness_status == "signature_index_ready":
            signature_ready_run_count += 1
        pressure_score = round(
            run_candidate_count * 1.0
            + run_cluster_count * 0.5
            + max(0.0, 0.75 - run_uniqueness_rate)
            + max(0.0, 0.8 - run_saved_information_hit_rate),
            3,
        )
        run_profiles.append(
            {
                "run_id": run_id,
                "script_id": script_id,
                "acceptance_status": _generated_quality_acceptance_status(run_summary),
                "signature_readiness_status": readiness_status,
                "signature_pressure_score": pressure_score,
                "useful_text_digest_count": run_useful_text_digest_count,
                "unique_useful_text_digest_count": run_unique_useful_text_digest_count,
                "useful_text_uniqueness_rate": run_uniqueness_rate,
                "readability_signal_count": run_readability_signal_count,
                "low_noise_readable_rate": run_low_noise_readable_rate,
                "saved_information_hit_rate": run_saved_information_hit_rate,
                "near_duplicate_fingerprint_count": run_near_duplicate_fingerprint_count,
                "near_duplicate_candidate_count": run_candidate_count,
                "near_duplicate_cluster_count": run_cluster_count,
                "recommended_index_action": _near_duplicate_signature_action(readiness_status, run_candidate_count),
            }
        )

    run_profiles.sort(
        key=lambda item: (
            -float(item["signature_pressure_score"]),
            str(item["signature_readiness_status"]),
            -int(item["run_id"]),
        )
    )
    run_profile_preview = run_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
        "source": "generated_script_runs.saved_information_summary_near_duplicate_evidence",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": len(run_summaries) - profiled_run_count,
        "signature_ready_run_count": signature_ready_run_count,
        "useful_text_digest_count": useful_text_digest_count,
        "unique_useful_text_digest_count": unique_useful_text_digest_count,
        "useful_text_uniqueness_rate": (
            round(unique_useful_text_digest_count / useful_text_digest_count, 2)
            if useful_text_digest_count
            else 0.0
        ),
        "near_duplicate_candidate_count": near_duplicate_candidate_count,
        "near_duplicate_cluster_count": near_duplicate_cluster_count,
        "signature_readiness_counts": dict(sorted(readiness_counts.items())),
        "run_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profile_count": len(run_profile_preview),
        "run_profile_total_count": len(run_profiles),
        "run_profile_truncated": len(run_profiles) > SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profiles": run_profile_preview,
        "signature_index_policy": {
            "reference": "datasketch_minhash_lsh_saved_useful_text_signatures",
            "signature_source": "saved_information_summary.useful_text_digest_and_readability_signal",
            "minimum_saved_information_hit_rate": 0.8,
            "minimum_low_noise_readable_rate": 0.5,
            "minimum_useful_text_digest_count": 1,
            "lsh_candidate_generation_only": True,
            "storage_skip_requires_manual_strategy": True,
            "raw_text_persisted": False,
            "raw_field_values_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _near_duplicate_signature_readiness_status(
    *,
    useful_text_digest_count: int,
    readability_signal_count: int,
    low_noise_readable_rate: float,
    saved_information_hit_rate: float,
) -> str:
    if useful_text_digest_count <= 0:
        return "missing_useful_text_digest"
    if readability_signal_count <= 0:
        return "missing_readability_signal"
    if saved_information_hit_rate < 0.8:
        return "saved_information_gap"
    if low_noise_readable_rate < 0.5:
        return "template_noise_pressure"
    return "signature_index_ready"


def _near_duplicate_signature_action(readiness_status: str, near_duplicate_candidate_count: int) -> str:
    if readiness_status in {"missing_useful_text_digest", "missing_readability_signal"}:
        return "collect_signature_evidence"
    if readiness_status == "saved_information_gap":
        return "improve_saved_information_capture"
    if readiness_status == "template_noise_pressure":
        return "tighten_save_policy_template_noise"
    if near_duplicate_candidate_count > 0:
        return "prepare_manual_lsh_storage_skip_review"
    return "eligible_for_lsh_signature_index"


def _generated_content_near_duplicate_index_feed_readiness_profile(
    run_summaries: list[dict[str, object]],
) -> dict[str, object]:
    profiled_run_count = 0
    index_feed_ready_run_count = 0
    signature_row_candidate_count = 0
    lsh_bucket_entry_candidate_count = 0
    manual_review_candidate_count = 0
    readiness_counts: Counter[str] = Counter()
    partition_counts: Counter[str] = Counter()
    action_counts: Counter[str] = Counter()
    feed_row_profiles: list[dict[str, object]] = []

    for run_summary in run_summaries:
        summary = run_summary.get("saved_information_summary")
        run_id = _int_summary_value(run_summary.get("id"))
        script_id = _int_summary_value(run_summary.get("script_id"))
        if not isinstance(summary, dict) or run_id is None or script_id is None:
            continue
        profiled_run_count += 1
        useful_text_digest_count = _int_summary_value(summary.get("useful_text_digest_count")) or 0
        unique_useful_text_digest_count = _int_summary_value(summary.get("unique_useful_text_digest_count")) or 0
        readability_signal_count = _int_summary_value(summary.get("readability_signal_count")) or 0
        low_noise_readable_count = _int_summary_value(summary.get("low_noise_readable_count")) or 0
        trial_count = _int_summary_value(summary.get("trial_count")) or 0
        saved_record_count = _int_summary_value(summary.get("saved_record_count")) or 0
        structured_field_count = _int_summary_value(summary.get("result_with_structured_fields_count")) or 0
        saved_observation_count = min(trial_count, saved_record_count + structured_field_count)
        saved_information_hit_rate = _rate(saved_observation_count, trial_count)
        low_noise_readable_rate = _rate(low_noise_readable_count, readability_signal_count)
        useful_text_uniqueness_rate = _rate(unique_useful_text_digest_count, useful_text_digest_count)
        advisory = summary.get("near_duplicate_storage_skip_advisory")
        near_duplicate_candidate_count = 0
        near_duplicate_cluster_count = 0
        if isinstance(advisory, dict):
            near_duplicate_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
            near_duplicate_cluster_count = _int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0

        readiness_status = _near_duplicate_index_feed_readiness_status(
            useful_text_digest_count=useful_text_digest_count,
            readability_signal_count=readability_signal_count,
            saved_information_hit_rate=saved_information_hit_rate,
            low_noise_readable_rate=low_noise_readable_rate,
        )
        readiness_counts[readiness_status] += 1
        if readiness_status == "index_feed_ready":
            index_feed_ready_run_count += 1
        signature_row_candidate_count += unique_useful_text_digest_count
        lsh_bucket_entry_candidate_count += unique_useful_text_digest_count * 32
        if near_duplicate_candidate_count > 0 or readiness_status == "template_noise_pressure":
            manual_review_candidate_count += 1
        partition_key = f"script-{script_id % 1024:04d}/window=recent"
        partition_counts[partition_key] += 1
        recommended_action = _near_duplicate_index_feed_action(readiness_status, near_duplicate_candidate_count)
        action_counts[recommended_action] += 1
        feed_row_profiles.append(
            {
                "profile": "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-row-v1",
                "run_id": run_id,
                "script_id": script_id,
                "acceptance_status": _generated_quality_acceptance_status(run_summary),
                "index_feed_readiness_status": readiness_status,
                "partition_key": partition_key,
                "signature_row_candidate_count": unique_useful_text_digest_count,
                "lsh_bucket_entry_candidate_count": unique_useful_text_digest_count * 32,
                "candidate_pair_review_count": near_duplicate_candidate_count,
                "near_duplicate_cluster_count": near_duplicate_cluster_count,
                "useful_text_digest_count": useful_text_digest_count,
                "unique_useful_text_digest_count": unique_useful_text_digest_count,
                "useful_text_uniqueness_rate": useful_text_uniqueness_rate,
                "readability_signal_count": readability_signal_count,
                "saved_information_hit_rate": saved_information_hit_rate,
                "low_noise_readable_rate": low_noise_readable_rate,
                "recommended_index_feed_action": recommended_action,
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_value_persisted": False,
                "raw_script_source_persisted": False,
            }
        )

    feed_row_profiles.sort(
        key=lambda item: (
            _near_duplicate_index_feed_status_rank(str(item["index_feed_readiness_status"])),
            -int(item["candidate_pair_review_count"]),
            -int(item["run_id"]),
        )
    )
    preview = feed_row_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    blockers: list[str] = []
    if not feed_row_profiles:
        blockers.append("index_feed_rows_missing")
    if index_feed_ready_run_count == 0:
        blockers.append("index_feed_ready_runs_missing")
    if signature_row_candidate_count == 0:
        blockers.append("signature_row_candidates_missing")
    index_feed_status = "index_feed_ready" if not blockers else "needs_more_index_feed_evidence"

    return {
        "profile": GENERATED_CONTENT_NEAR_DUPLICATE_INDEX_FEED_READINESS_PROFILE,
        "source": "generated_script_runs.saved_information_summary_for_near_duplicate_index_feed",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": len(run_summaries) - profiled_run_count,
        "index_feed_ready_run_count": index_feed_ready_run_count,
        "signature_row_candidate_count": signature_row_candidate_count,
        "lsh_bucket_entry_candidate_count": lsh_bucket_entry_candidate_count,
        "manual_review_candidate_count": manual_review_candidate_count,
        "index_feed_readiness": {
            "index_feed_status": index_feed_status,
            "blockers": blockers,
            "readiness_counts": dict(sorted(readiness_counts.items())),
            "recommended_action_counts": dict(sorted(action_counts.items())),
            "partition_counts": dict(sorted(partition_counts.items())),
        },
        "feed_row_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "feed_row_profile_count": len(preview),
        "feed_row_profile_total_count": len(feed_row_profiles),
        "feed_row_profile_truncated": len(feed_row_profiles) > SCORECARD_PROFILE_ITEM_LIMIT,
        "feed_row_profiles": preview,
        "index_feed_contract": {
            "source_profile": "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
            "target_index_plan": GENERATED_CONTENT_NEAR_DUPLICATE_INDEX_PLAN_PROFILE,
            "signature_source": "saved_information_summary.useful_text_digest_and_readability_signal",
            "partition_key": "script_id_mod_1024_plus_recent_signature_window",
            "lsh_band_count_assumption": 32,
            "candidate_generation_only": True,
            "storage_skip_requires_manual_strategy": True,
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_feed_row_profiles",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_index_writer",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _near_duplicate_index_feed_readiness_status(
    *,
    useful_text_digest_count: int,
    readability_signal_count: int,
    saved_information_hit_rate: float,
    low_noise_readable_rate: float,
) -> str:
    signature_status = _near_duplicate_signature_readiness_status(
        useful_text_digest_count=useful_text_digest_count,
        readability_signal_count=readability_signal_count,
        saved_information_hit_rate=saved_information_hit_rate,
        low_noise_readable_rate=low_noise_readable_rate,
    )
    if signature_status == "signature_index_ready":
        return "index_feed_ready"
    return signature_status


def _near_duplicate_index_feed_action(readiness_status: str, near_duplicate_candidate_count: int) -> str:
    if readiness_status == "index_feed_ready" and near_duplicate_candidate_count > 0:
        return "prepare_candidate_pair_review_feed"
    if readiness_status == "index_feed_ready":
        return "eligible_for_index_feed"
    return _near_duplicate_signature_action(readiness_status, near_duplicate_candidate_count)


def _near_duplicate_index_feed_status_rank(status: str) -> int:
    return {
        "template_noise_pressure": 0,
        "saved_information_gap": 1,
        "missing_useful_text_digest": 2,
        "missing_readability_signal": 3,
        "index_feed_ready": 4,
    }.get(status, 99)


def _structured_metadata_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    trial_count = 0
    successful_trial_count = 0
    result_with_metadata_count = 0
    metadata_item_count = 0
    vocabulary_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    field_counts: Counter[str] = Counter()
    type_profile_input_truncated = False
    field_profile_input_truncated = False
    type_total_count_lower_bound = 0
    field_total_count_lower_bound = 0
    for run_summary in run_summaries:
        summary = run_summary.get("structured_metadata_summary")
        if not isinstance(summary, dict):
            continue
        profiled_run_count += 1
        trial_count += _int_summary_value(summary.get("trial_count")) or 0
        successful_trial_count += _int_summary_value(summary.get("successful_trial_count")) or 0
        result_with_metadata_count += _int_summary_value(summary.get("result_with_structured_metadata_count")) or 0
        metadata_item_count += _int_summary_value(summary.get("structured_metadata_item_count")) or 0
        vocabularies = summary.get("vocabulary_counts")
        if isinstance(vocabularies, dict):
            for vocabulary, count in vocabularies.items():
                normalized = _structured_metadata_vocabulary(vocabulary)
                count_value = _int_summary_value(count) or 0
                if normalized is not None and count_value > 0:
                    vocabulary_counts[normalized] += count_value
        _increment_profile_counter_from_profiles(type_counts, summary.get("type_profiles"), key="type")
        type_total_count = _int_summary_value(summary.get("type_profile_total_count"))
        if type_total_count is not None:
            type_total_count_lower_bound = max(type_total_count_lower_bound, type_total_count)
        if summary.get("type_profile_truncated") is True:
            type_profile_input_truncated = True
        _increment_profile_counter_from_profiles(field_counts, summary.get("field_profiles"), key="field")
        field_total_count = _int_summary_value(summary.get("field_profile_total_count"))
        if field_total_count is not None:
            field_total_count_lower_bound = max(field_total_count_lower_bound, field_total_count)
        if summary.get("field_profile_truncated") is True:
            field_profile_input_truncated = True
    type_profiles = _profile_counter_items(type_counts, label="type")[:SCORECARD_PROFILE_ITEM_LIMIT]
    field_profiles = _profile_counter_items(field_counts, label="field")[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": STRUCTURED_METADATA_SCORECARD_PROFILE,
        "source": "generated_script_runs.structured_metadata_summary",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": len(run_summaries) - profiled_run_count,
        "trial_count": trial_count,
        "successful_trial_count": successful_trial_count,
        "result_with_structured_metadata_count": result_with_metadata_count,
        "structured_metadata_item_count": metadata_item_count,
        "structured_metadata_hit_rate": round(result_with_metadata_count / trial_count, 2) if trial_count else 0.0,
        "vocabulary_counts": dict(sorted(vocabulary_counts.items())),
        "type_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "type_profile_count": len(type_profiles),
        "type_profile_total_count": max(len(type_counts), type_total_count_lower_bound),
        "type_profile_truncated": type_profile_input_truncated or len(type_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "type_profiles": type_profiles,
        "field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profile_count": len(field_profiles),
        "field_profile_total_count": max(len(field_counts), field_total_count_lower_bound),
        "field_profile_truncated": field_profile_input_truncated or len(field_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profiles": field_profiles,
        "structured_metadata_policy": {
            "reference": "extruct_json_ld_microdata_rdfa_opengraph_microformats_dublin_core",
            "saved_information_use": "prefer_embedded_structured_facts_as_compact_extraction_evidence",
            "raw_metadata_values_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_metadata_store",
            "not_raw_metadata_values",
            "not_entity_resolution",
            "not_schema_org_validation",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
        ],
    }


def _quality_improvement_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    scripts: dict[int, list[dict[str, object]]] = {}
    for run_summary in run_summaries:
        script_id = _int_summary_value(run_summary.get("script_id"))
        run_id = _int_summary_value(run_summary.get("id"))
        if script_id is None or run_id is None:
            continue
        saved_summary = run_summary.get("saved_information_summary")
        validation_summary = run_summary.get("validation_outcome_summary")
        runtime_summary = run_summary.get("runtime_failure_summary")
        if not isinstance(saved_summary, dict) and not isinstance(validation_summary, dict) and not isinstance(runtime_summary, dict):
            continue
        scripts.setdefault(script_id, []).append(run_summary)

    status_counts: dict[str, int] = {}
    script_profiles: list[dict[str, object]] = []
    for script_id, script_runs in scripts.items():
        ordered_runs = sorted(
            script_runs,
            key=lambda item: _int_summary_value(item.get("id")) or 0,
        )
        first_run = ordered_runs[0]
        latest_run = ordered_runs[-1]
        first_quality = _generated_quality_run_metrics(first_run)
        latest_quality = _generated_quality_run_metrics(latest_run)
        run_count = len(ordered_runs)
        if run_count < 2:
            improvement_status = "insufficient_history"
        else:
            delta = latest_quality["quality_score"] - first_quality["quality_score"]
            if delta > 0:
                improvement_status = "improving"
            elif delta < 0:
                improvement_status = "regressing"
            else:
                improvement_status = "flat"
        status_counts[improvement_status] = status_counts.get(improvement_status, 0) + 1
        script_profiles.append(
            {
                "script_id": script_id,
                "run_count": run_count,
                "first_run_id": _int_summary_value(first_run.get("id")),
                "latest_run_id": _int_summary_value(latest_run.get("id")),
                "first_quality_score": first_quality["quality_score"],
                "latest_quality_score": latest_quality["quality_score"],
                "quality_score_delta": round(latest_quality["quality_score"] - first_quality["quality_score"], 3),
                "saved_information_hit_rate_delta": round(
                    latest_quality["saved_information_hit_rate"] - first_quality["saved_information_hit_rate"],
                    3,
                ),
                "low_noise_readable_rate_delta": round(
                    latest_quality["low_noise_readable_rate"] - first_quality["low_noise_readable_rate"],
                    3,
                ),
                "failed_quality_metric_count_delta": (
                    latest_quality["failed_quality_metric_count"] - first_quality["failed_quality_metric_count"]
                ),
                "failed_schema_field_count_delta": (
                    latest_quality["failed_schema_field_count"] - first_quality["failed_schema_field_count"]
                ),
                "near_duplicate_candidate_count_delta": (
                    latest_quality["near_duplicate_candidate_count"] - first_quality["near_duplicate_candidate_count"]
                ),
                "latest_acceptance_status": _generated_quality_acceptance_status(latest_run),
                "improvement_status": improvement_status,
            }
        )

    status_rank = {"improving": 0, "regressing": 1, "flat": 2, "insufficient_history": 3}
    script_profiles.sort(
        key=lambda item: (
            status_rank.get(str(item["improvement_status"]), 99),
            int(item["script_id"]),
        )
    )
    script_profile_total_count = len(script_profiles)
    script_profile_preview = script_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": "whylogs-evidently-inspired-generated-quality-improvement-profile-v1",
        "source": "generated_script_runs.validation_outcome_summary_and_saved_information_summary",
        "input_run_count": len(run_summaries),
        "profiled_script_count": len(scripts),
        "multi_run_script_count": sum(1 for runs in scripts.values() if len(runs) >= 2),
        "improvement_status_counts": dict(sorted(status_counts.items())),
        "script_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "script_profile_count": len(script_profile_preview),
        "script_profile_total_count": script_profile_total_count,
        "script_profile_truncated": script_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "script_profiles": script_profile_preview,
        "quality_score_components": [
            "saved_information_hit_rate",
            "low_noise_readable_rate",
            "validation_quality_gate",
            "repair_pressure_penalty",
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_script_profiles",
            "not_time_series_store",
            "not_model_training_signal",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
        ],
    }


def _generated_quality_run_metrics(run_summary: dict[str, object]) -> dict[str, object]:
    saved_summary = run_summary.get("saved_information_summary")
    validation_summary = run_summary.get("validation_outcome_summary")
    runtime_summary = run_summary.get("runtime_failure_summary")
    saved_information_hit_rate = 0.0
    low_noise_readable_rate = 0.0
    near_duplicate_candidate_count = 0
    if isinstance(saved_summary, dict):
        trial_count = _int_summary_value(saved_summary.get("trial_count")) or 0
        result_with_structured_fields_count = _int_summary_value(
            saved_summary.get("result_with_structured_fields_count")
        ) or 0
        saved_record_count = _int_summary_value(saved_summary.get("saved_record_count")) or 0
        saved_observation_count = min(trial_count, result_with_structured_fields_count + saved_record_count)
        saved_information_hit_rate = round(saved_observation_count / trial_count, 2) if trial_count else 0.0

        readability_signal_count = _int_summary_value(saved_summary.get("readability_signal_count")) or 0
        low_noise_readable_count = _int_summary_value(saved_summary.get("low_noise_readable_count")) or 0
        low_noise_readable_rate = (
            round(low_noise_readable_count / readability_signal_count, 2) if readability_signal_count else 0.0
        )
        advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
        if isinstance(advisory, dict):
            near_duplicate_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0

    failed_quality_metric_count = 0
    failed_schema_field_count = 0
    validation_gate_score = 0.0
    if isinstance(validation_summary, dict):
        failed_quality_metric_count = _int_summary_value(validation_summary.get("failed_quality_metric_total_count")) or 0
        failed_schema_field_count = _int_summary_value(validation_summary.get("failed_schema_field_total_count")) or 0
        if validation_summary.get("quality_gate_status") == "passed":
            validation_gate_score = 1.0
        elif validation_summary.get("quality_gate_status") == "needs_repair":
            validation_gate_score = 0.0
        else:
            validation_gate_score = 0.5
    elif run_summary.get("acceptance", {}).get("status") == "accepted" if isinstance(run_summary.get("acceptance"), dict) else False:
        validation_gate_score = 1.0
    else:
        validation_gate_score = 0.5

    runtime_failure_count = 0
    if isinstance(runtime_summary, dict):
        runtime_failure_count = _int_summary_value(runtime_summary.get("failed_trial_count")) or 0
    repair_pressure = failed_quality_metric_count + failed_schema_field_count + near_duplicate_candidate_count + runtime_failure_count
    repair_pressure_penalty = min(repair_pressure, 4) / 4
    quality_score = round(
        max(
            0.0,
            min(
                1.0,
                (
                    saved_information_hit_rate * 0.35
                    + low_noise_readable_rate * 0.25
                    + validation_gate_score * 0.3
                    + (1.0 - repair_pressure_penalty) * 0.1
                ),
            ),
        ),
        3,
    )
    return {
        "quality_score": quality_score,
        "saved_information_hit_rate": saved_information_hit_rate,
        "low_noise_readable_rate": low_noise_readable_rate,
        "failed_quality_metric_count": failed_quality_metric_count,
        "failed_schema_field_count": failed_schema_field_count,
        "near_duplicate_candidate_count": near_duplicate_candidate_count,
    }


def _generated_quality_acceptance_status(run_summary: dict[str, object]) -> str | None:
    acceptance = run_summary.get("acceptance")
    if not isinstance(acceptance, dict):
        return None
    return _optional_str(acceptance.get("status"))


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 2) if denominator else 0.0


def _learning_backlog_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    latest_by_script: dict[int, dict[str, object]] = {}
    for run_summary in run_summaries:
        script_id = _int_summary_value(run_summary.get("script_id"))
        run_id = _int_summary_value(run_summary.get("id"))
        if script_id is None or run_id is None:
            continue
        current = latest_by_script.get(script_id)
        current_id = _int_summary_value(current.get("id")) if isinstance(current, dict) else None
        if current is None or current_id is None or run_id > current_id:
            latest_by_script[script_id] = run_summary

    signal_counts: dict[str, int] = {}
    priority_counts: dict[str, int] = {}
    backlog_items: list[dict[str, object]] = []
    for script_id, run_summary in latest_by_script.items():
        item = _learning_backlog_item(script_id, run_summary)
        priority = str(item["learning_priority"])
        priority_counts[priority] = priority_counts.get(priority, 0) + 1
        for signal in item["signals"]:
            signal_text = str(signal)
            signal_counts[signal_text] = signal_counts.get(signal_text, 0) + 1
        backlog_items.append(item)

    priority_rank = {"critical": 0, "high": 1, "medium": 2, "monitor": 3}
    backlog_items.sort(
        key=lambda item: (
            priority_rank.get(str(item["learning_priority"]), 99),
            -float(item["learning_score"]),
            int(item["script_id"]),
        )
    )
    item_total_count = len(backlog_items)
    item_preview = backlog_items[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": GENERATED_LEARNING_BACKLOG_PROFILE,
        "source": "generated_script_runs.compact_quality_runtime_and_repair_summaries",
        "input_run_count": len(run_summaries),
        "profiled_script_count": len(latest_by_script),
        "learning_backlog_item_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "learning_backlog_item_count": len(item_preview),
        "learning_backlog_item_total_count": item_total_count,
        "learning_backlog_truncated": item_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "learning_priority_counts": dict(sorted(priority_counts.items())),
        "learning_signal_counts": dict(sorted(signal_counts.items())),
        "backlog_items": item_preview,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_backlog_items",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_learning_export_readiness_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    readiness_counts: dict[str, int] = {}
    learning_priority_counts: dict[str, int] = {}
    learning_signal_counts: dict[str, int] = {}
    export_row_profiles: list[dict[str, object]] = []
    validation_profiled_count = 0
    saved_information_profiled_count = 0
    runtime_failure_profiled_count = 0
    selector_profiled_count = 0
    learning_signal_profiled_count = 0

    for run_summary in run_summaries:
        script_id = _int_summary_value(run_summary.get("script_id"))
        run_id = _int_summary_value(run_summary.get("id"))
        if script_id is None or run_id is None:
            continue
        row_profile = _generated_learning_export_row_profile(run_summary)
        readiness = str(row_profile["export_readiness_status"])
        readiness_counts[readiness] = readiness_counts.get(readiness, 0) + 1
        priority = str(row_profile["learning_priority"])
        learning_priority_counts[priority] = learning_priority_counts.get(priority, 0) + 1
        for signal in row_profile["learning_signals"]:
            signal_text = str(signal)
            learning_signal_counts[signal_text] = learning_signal_counts.get(signal_text, 0) + 1
        if row_profile["validation_evidence_present"]:
            validation_profiled_count += 1
        if row_profile["saved_information_evidence_present"]:
            saved_information_profiled_count += 1
        if row_profile["runtime_failure_evidence_present"]:
            runtime_failure_profiled_count += 1
        if row_profile["selector_evidence_present"]:
            selector_profiled_count += 1
        if row_profile["learning_signal_present"]:
            learning_signal_profiled_count += 1
        export_row_profiles.append(row_profile)

    readiness_rank = {
        "export_ready": 0,
        "needs_manual_review_label": 1,
        "needs_learning_signal": 2,
        "needs_saved_information_evidence": 3,
        "needs_validation_evidence": 4,
    }
    export_row_profiles.sort(
        key=lambda item: (
            readiness_rank.get(str(item["export_readiness_status"]), 99),
            -float(item["learning_score"]),
            int(item["script_id"]),
            int(item["run_id"]),
        )
    )
    input_run_count = len(run_summaries)
    row_profile_total_count = len(export_row_profiles)
    row_profile_preview = export_row_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": GENERATED_LEARNING_EXPORT_READINESS_PROFILE,
        "source": "generated_script_runs.compact_learning_summaries",
        "input_run_count": input_run_count,
        "profiled_run_count": row_profile_total_count,
        "export_ready_run_count": readiness_counts.get("export_ready", 0),
        "export_readiness_counts": dict(sorted(readiness_counts.items())),
        "learning_priority_counts": dict(sorted(learning_priority_counts.items())),
        "learning_signal_counts": dict(sorted(learning_signal_counts.items())),
        "evidence_coverage": {
            "validation_outcome_coverage_rate": _rate(validation_profiled_count, input_run_count),
            "saved_information_coverage_rate": _rate(saved_information_profiled_count, input_run_count),
            "runtime_failure_coverage_rate": _rate(runtime_failure_profiled_count, input_run_count),
            "selector_evidence_coverage_rate": _rate(selector_profiled_count, input_run_count),
            "learning_signal_coverage_rate": _rate(learning_signal_profiled_count, input_run_count),
        },
        "export_row_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "export_row_profile_count": len(row_profile_preview),
        "export_row_profile_total_count": row_profile_total_count,
        "export_row_profile_truncated": row_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "export_row_profiles": row_profile_preview,
        "export_partition_contract": {
            "evidence_schema_version": "generated-learning-export-row-v1",
            "export_window": "recent_generated_script_runs",
            "partition_key": "script_id_hash_plus_run_id_bucket",
            "shard_key_fields": ["script_id", "run_id"],
            "row_identity": "script_id_run_id_evidence_schema_version",
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_values_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_export_row_profiles",
            "not_runtime_export_job",
            "not_snapshot_writer",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_learning_export_row_profile(run_summary: dict[str, object]) -> dict[str, object]:
    script_id = _int_summary_value(run_summary.get("script_id")) or 0
    run_id = _int_summary_value(run_summary.get("id")) or 0
    backlog_item = _learning_backlog_item(script_id, run_summary)
    validation_present = isinstance(run_summary.get("validation_outcome_summary"), dict)
    saved_present = isinstance(run_summary.get("saved_information_summary"), dict)
    runtime_present = isinstance(run_summary.get("runtime_failure_summary"), dict)
    selector_present = isinstance(run_summary.get("selector_relocation_summary"), dict)
    learning_signal_present = any(signal != "accepted_baseline" for signal in backlog_item["signals"])
    readiness = _generated_learning_export_readiness_status(
        validation_present=validation_present,
        saved_present=saved_present,
        learning_signal_present=learning_signal_present,
        acceptance_status=_optional_str(backlog_item.get("latest_acceptance_status")),
    )
    evidence = backlog_item["evidence"] if isinstance(backlog_item.get("evidence"), dict) else {}
    return {
        "script_id": script_id,
        "run_id": run_id,
        "acceptance_status": backlog_item.get("latest_acceptance_status"),
        "export_readiness_status": readiness,
        "learning_priority": backlog_item["learning_priority"],
        "learning_score": backlog_item["learning_score"],
        "learning_signals": backlog_item["signals"],
        "recommended_focus": backlog_item["recommended_focus"],
        "validation_evidence_present": validation_present,
        "saved_information_evidence_present": saved_present,
        "runtime_failure_evidence_present": runtime_present,
        "selector_evidence_present": selector_present,
        "learning_signal_present": learning_signal_present,
        "quality_counters": {
            "failed_expectation_count": evidence.get("failed_expectation_count", 0),
            "failed_quality_metric_count": evidence.get("failed_quality_metric_count", 0),
            "failed_schema_field_count": evidence.get("failed_schema_field_count", 0),
            "runtime_failed_trial_count": evidence.get("runtime_failed_trial_count", 0),
            "selector_drift_failed_trial_count": evidence.get("selector_drift_failed_trial_count", 0),
        },
        "saved_information_rates": {
            "saved_information_hit_rate": evidence.get("saved_information_hit_rate", 0.0),
            "low_noise_readable_rate": evidence.get("low_noise_readable_rate", 0.0),
            "near_duplicate_storage_skip_candidate_count": evidence.get(
                "near_duplicate_storage_skip_candidate_count",
                0,
            ),
        },
        "label_requirements": {
            "human_review_label_required": readiness == "needs_manual_review_label",
            "promotion_decision_required": False,
            "repair_outcome_required": False,
        },
    }


def _generated_learning_export_readiness_status(
    *,
    validation_present: bool,
    saved_present: bool,
    learning_signal_present: bool,
    acceptance_status: str | None,
) -> str:
    if not validation_present:
        return "needs_validation_evidence"
    if not saved_present:
        return "needs_saved_information_evidence"
    if learning_signal_present:
        return "export_ready"
    if acceptance_status == "accepted":
        return "needs_manual_review_label"
    return "needs_learning_signal"


def _generated_learning_sample_manifest_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    readiness_profile = _generated_learning_export_readiness_profile(run_summaries)
    export_rows = [
        item
        for item in readiness_profile.get("export_row_profiles", [])
        if isinstance(item, dict)
    ]
    manifest_entries = [_generated_learning_sample_manifest_entry(item) for item in export_rows]
    split_counts: Counter[str] = Counter(str(item["split"]) for item in manifest_entries)
    readiness_counts: Counter[str] = Counter(str(item["export_readiness_status"]) for item in manifest_entries)
    priority_counts: Counter[str] = Counter(str(item["learning_priority"]) for item in manifest_entries)
    label_requirement_counts: Counter[str] = Counter()
    for item in manifest_entries:
        requirements = item.get("label_requirements")
        if not isinstance(requirements, dict):
            continue
        for key, value in requirements.items():
            if value is True:
                label_requirement_counts[str(key)] += 1
    return {
        "profile": GENERATED_LEARNING_SAMPLE_MANIFEST_PROFILE,
        "source": "generated_script_runs.compact_learning_export_rows",
        "input_run_count": len(run_summaries),
        "manifest_entry_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "manifest_entry_count": len(manifest_entries),
        "manifest_entry_total_count": readiness_profile.get("export_row_profile_total_count", len(manifest_entries)),
        "manifest_entry_truncated": bool(readiness_profile.get("export_row_profile_truncated")),
        "split_counts": dict(sorted(split_counts.items())),
        "export_readiness_counts": dict(sorted(readiness_counts.items())),
        "learning_priority_counts": dict(sorted(priority_counts.items())),
        "label_requirement_counts": dict(sorted(label_requirement_counts.items())),
        "manifest_entries": manifest_entries,
        "sample_manifest_contract": {
            "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-contract-v1",
            "sample_key": "generated_learning_sample_v1:script_id:run_id:evidence_schema_version",
            "sample_key_hash_returned": True,
            "split_policy": "deterministic_sha256_mod_5_holdout",
            "holdout_bucket_modulus": 5,
            "holdout_bucket_value": 0,
            "feature_source": "compact_generated_run_learning_export_row",
            "label_source": "human_review_or_promotion_or_repair_outcome_future_label",
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_values_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
        },
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "api_key_returned": False,
        "limitations": [
            "read_only_manifest_profile",
            "recent_runs_only",
            "bounded_manifest_entries",
            "compact_learning_evidence_only",
            "not_runtime_export_job",
            "not_snapshot_writer",
            "not_training_sample_table",
            "not_holdout_dataset_store",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_learning_sample_manifest_entry(row_profile: dict[str, object]) -> dict[str, object]:
    script_id = _int_summary_value(row_profile.get("script_id")) or 0
    run_id = _int_summary_value(row_profile.get("run_id")) or 0
    evidence_schema_version = "generated-learning-export-row-v1"
    sample_key = f"generated_learning_sample_v1:{script_id}:{run_id}:{evidence_schema_version}"
    digest = hashlib.sha256(sample_key.encode("utf-8")).hexdigest()
    bucket = int(digest[:8], 16) % 5
    split = "holdout" if bucket == 0 else "train"
    return {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-entry-v1",
        "sample_key_hash_prefix": digest[:16],
        "script_id": script_id,
        "run_id": run_id,
        "evidence_schema_version": evidence_schema_version,
        "split": split,
        "split_bucket": bucket,
        "acceptance_status": row_profile.get("acceptance_status"),
        "export_readiness_status": row_profile.get("export_readiness_status"),
        "learning_priority": row_profile.get("learning_priority"),
        "learning_score": row_profile.get("learning_score"),
        "learning_signal_count": _profile_value_count(row_profile.get("learning_signals")),
        "recommended_focus_count": _profile_value_count(row_profile.get("recommended_focus")),
        "validation_evidence_present": row_profile.get("validation_evidence_present") is True,
        "saved_information_evidence_present": row_profile.get("saved_information_evidence_present") is True,
        "runtime_failure_evidence_present": row_profile.get("runtime_failure_evidence_present") is True,
        "selector_evidence_present": row_profile.get("selector_evidence_present") is True,
        "learning_signal_present": row_profile.get("learning_signal_present") is True,
        "quality_counters": row_profile.get("quality_counters") if isinstance(row_profile.get("quality_counters"), dict) else {},
        "saved_information_rates": (
            row_profile.get("saved_information_rates")
            if isinstance(row_profile.get("saved_information_rates"), dict)
            else {}
        ),
        "label_requirements": (
            row_profile.get("label_requirements") if isinstance(row_profile.get("label_requirements"), dict) else {}
        ),
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }


def _record_learning_sample_label(
    db: Session,
    *,
    sample_key_hash_prefix: str,
    evidence_schema_version: str,
    split: str,
    label_kind: str,
    label_value: str,
    source: str,
    script_id: int | None = None,
    run_id: int | None = None,
    label_status: str = "recorded",
    confidence_bucket: str | None = None,
    reviewer_id: str | None = None,
    label_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    sample_hash = _required_hash_prefix(sample_key_hash_prefix, field_name="sample_key_hash_prefix")
    schema_version = _required_compact_text(
        evidence_schema_version,
        field_name="evidence_schema_version",
        max_length=96,
    )
    split_value = _required_learning_sample_split(split)
    kind = _required_learning_sample_label_kind(label_kind)
    value = _required_learning_sample_label_value(label_value)
    status = _required_learning_sample_label_status(label_status)
    confidence = _optional_learning_confidence_bucket(confidence_bucket)
    source_value = _required_compact_text(source, field_name="source", max_length=120).lower()
    normalized_script_id = _optional_learning_sample_id(script_id, field_name="script_id")
    normalized_run_id = _optional_learning_sample_id(run_id, field_name="run_id")
    reviewer_hash_prefix = _optional_identity_hash_prefix(reviewer_id)
    metadata = _sanitize_learning_sample_label_metadata(label_metadata)
    label_key = _learning_sample_label_key(
        sample_key_hash_prefix=sample_hash,
        evidence_schema_version=schema_version,
        split=split_value,
        label_kind=kind,
        label_value=value,
        label_status=status,
        source=source_value,
        reviewer_hash_prefix=reviewer_hash_prefix,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SAMPLE_LABEL_RECORD_PROFILE,
            "record_status": "not_persisted_removed_ledger",
            "inserted_label_count": 0,
            "already_recorded_label_count": 0,
            "label_key_hash_prefix": hashlib.sha256(label_key.encode("utf-8")).hexdigest()[:16],
            "sample_key_hash_prefix": sample_hash,
            "split": split_value,
            "label_kind": kind,
            "label_value": value,
            "label_status": status,
            "removed_table": "generated_learning_sample_labels",
            "removed_ledger_table_query": False,
            "label": None,
            "label_contract": _learning_sample_label_contract(),
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "reviewer_identity_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_sample_label_ledger_not_persisted",
                "idempotent_label_key",
                "not_training_sample_table",
                "not_raw_sample_warehouse",
                "not_label_studio_task_exporter",
                "not_holdout_dataset_store",
                "not_training_job",
                "raw_urls_not_returned",
                "raw_text_not_returned",
                "raw_field_values_not_returned",
                "raw_prompts_not_returned",
                "raw_completions_not_returned",
                "reviewer_identity_not_returned",
            ],
        }
    existing = (
        db.query(GeneratedLearningSampleLabel)
        .filter(GeneratedLearningSampleLabel.label_key == label_key)
        .first()
    )
    inserted = False
    row = existing
    if row is None:
        row = GeneratedLearningSampleLabel(
            label_key=label_key,
            sample_key_hash_prefix=sample_hash,
            script_id=normalized_script_id,
            run_id=normalized_run_id,
            evidence_schema_version=schema_version,
            split=split_value,
            label_kind=kind,
            label_value=value,
            label_status=status,
            confidence_bucket=confidence,
            source=source_value,
            reviewer_hash_prefix=reviewer_hash_prefix,
            label_json={
                "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-label-compact-v1",
                "label_metadata": metadata,
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_values_persisted": False,
                "raw_prompt_persisted": False,
                "raw_completion_persisted": False,
                "reviewer_identity_persisted": False,
            },
        )
        db.add(row)
        inserted = True
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return {
        "profile": GENERATED_LEARNING_SAMPLE_LABEL_RECORD_PROFILE,
        "inserted_label_count": 1 if inserted else 0,
        "already_recorded_label_count": 0 if inserted else 1,
        "label": _serialize_learning_sample_label(row),
        "label_contract": _learning_sample_label_contract(),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "reviewer_identity_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_learning_sample_label_ledger_write",
            "idempotent_label_key",
            "not_training_sample_table",
            "not_raw_sample_warehouse",
            "not_label_studio_task_exporter",
            "not_holdout_dataset_store",
            "not_training_job",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "reviewer_identity_not_returned",
        ],
    }


def _learning_sample_label_profile(
    db: Session,
    *,
    limit: int,
    split: str | None = None,
    label_kind: str | None = None,
    label_status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    split_filter = _optional_learning_sample_split(split)
    kind_filter = _optional_learning_sample_label_kind(label_kind)
    status_filter = _optional_learning_sample_label_status(label_status)
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SAMPLE_LABEL_PROFILE,
            "label_source": "generated_learning_sample_labels",
            "authoritative_learning_sample_label_ledger": False,
            "split_filter": split_filter,
            "label_kind_filter": kind_filter,
            "label_status_filter": status_filter,
            "label_limit": limit,
            "label_count": 0,
            "label_total_count_in_sample": 0,
            "label_truncated": False,
            "split_counts": {},
            "label_kind_counts": {},
            "label_value_counts": {},
            "label_status_counts": {"skipped_removed_ledger": 1},
            "labels": [],
            "label_contract": _learning_sample_label_contract(),
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_learning_sample_labels",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "reviewer_identity_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_sample_label_ledger_unavailable",
                "compact_learning_sample_label_metadata_only",
                "not_training_sample_table",
                "not_raw_sample_warehouse",
                "not_label_studio_task_exporter",
                "not_holdout_dataset_store",
                "not_training_job",
            ],
        }
    query = db.query(GeneratedLearningSampleLabel)
    if split_filter is not None:
        query = query.filter(GeneratedLearningSampleLabel.split == split_filter)
    if kind_filter is not None:
        query = query.filter(GeneratedLearningSampleLabel.label_kind == kind_filter)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSampleLabel.label_status == status_filter)
    rows = query.order_by(GeneratedLearningSampleLabel.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    split_counts: Counter[str] = Counter(str(getattr(row, "split", "unknown") or "unknown") for row in rows)
    kind_counts: Counter[str] = Counter(str(getattr(row, "label_kind", "unknown") or "unknown") for row in rows)
    value_counts: Counter[str] = Counter(str(getattr(row, "label_value", "unknown") or "unknown") for row in rows)
    status_counts: Counter[str] = Counter(str(getattr(row, "label_status", "unknown") or "unknown") for row in rows)
    return {
        "profile": GENERATED_LEARNING_SAMPLE_LABEL_PROFILE,
        "label_source": "generated_learning_sample_labels",
        "authoritative_learning_sample_label_ledger": True,
        "split_filter": split_filter,
        "label_kind_filter": kind_filter,
        "label_status_filter": status_filter,
        "label_limit": limit,
        "label_count": len(rows),
        "label_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "label_truncated": truncated,
        "split_counts": dict(sorted(split_counts.items())),
        "label_kind_counts": dict(sorted(kind_counts.items())),
        "label_value_counts": dict(sorted(value_counts.items())),
        "label_status_counts": dict(sorted(status_counts.items())),
        "labels": [_serialize_learning_sample_label(row) for row in rows],
        "label_contract": _learning_sample_label_contract(),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "reviewer_identity_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_learning_sample_label_sample",
            "compact_learning_sample_label_metadata_only",
            "not_training_sample_table",
            "not_raw_sample_warehouse",
            "not_label_studio_task_exporter",
            "not_holdout_dataset_store",
            "not_training_job",
        ],
    }


def _learning_holdout_label_readiness_profile(
    db: Session,
    run_summaries: list[dict[str, object]],
    *,
    label_limit: int,
    min_label_coverage_ratio: float,
) -> dict[str, object]:
    required_coverage = _required_ratio_value(
        min_label_coverage_ratio,
        field_name="min_label_coverage_ratio",
    )
    manifest = _generated_learning_sample_manifest_profile(run_summaries)
    holdout_entries = [
        item
        for item in manifest.get("manifest_entries", [])
        if isinstance(item, dict) and item.get("split") == "holdout"
    ]
    if _is_sqlalchemy_session(db):
        rows = []
    else:
        rows = (
            db.query(GeneratedLearningSampleLabel)
            .filter(GeneratedLearningSampleLabel.split == "holdout")
            .filter(GeneratedLearningSampleLabel.label_status == "recorded")
            .order_by(GeneratedLearningSampleLabel.created_at.desc())
            .limit(label_limit + 1)
            .all()
        )
    label_truncated = len(rows) > label_limit
    label_rows = rows[:label_limit]
    label_hashes = {
        str(getattr(row, "sample_key_hash_prefix", ""))
        for row in label_rows
        if getattr(row, "sample_key_hash_prefix", None)
    }
    holdout_hashes = [
        str(item.get("sample_key_hash_prefix"))
        for item in holdout_entries
        if item.get("sample_key_hash_prefix") is not None
    ]
    labeled_hashes = {value for value in holdout_hashes if value in label_hashes}
    missing_entries = [
        {
            "sample_key_hash_prefix": item.get("sample_key_hash_prefix"),
            "script_id": item.get("script_id"),
            "run_id": item.get("run_id"),
            "learning_priority": item.get("learning_priority"),
            "label_requirements": (
                item.get("label_requirements") if isinstance(item.get("label_requirements"), dict) else {}
            ),
        }
        for item in holdout_entries
        if item.get("sample_key_hash_prefix") not in labeled_hashes
    ][:SCORECARD_PROFILE_ITEM_LIMIT]
    holdout_count = len(holdout_entries)
    labeled_count = len(labeled_hashes)
    coverage_ratio = round(labeled_count / holdout_count, 4) if holdout_count else 0.0
    if holdout_count == 0:
        readiness_status = "no_holdout_samples"
    elif coverage_ratio >= required_coverage:
        readiness_status = "holdout_label_ready"
    elif labeled_count > 0:
        readiness_status = "partial_holdout_label_coverage"
    else:
        readiness_status = "missing_holdout_labels"
    label_kind_counts: Counter[str] = Counter(str(getattr(row, "label_kind", "unknown") or "unknown") for row in label_rows)
    label_value_counts: Counter[str] = Counter(str(getattr(row, "label_value", "unknown") or "unknown") for row in label_rows)
    return {
        "profile": GENERATED_LEARNING_HOLDOUT_LABEL_READINESS_PROFILE,
        "source": "learning_sample_manifest_profile_and_generated_learning_sample_labels",
        "readiness_status": readiness_status,
        "min_label_coverage_ratio": required_coverage,
        "holdout_sample_count": holdout_count,
        "labeled_holdout_sample_count": labeled_count,
        "missing_holdout_label_count": max(holdout_count - labeled_count, 0),
        "holdout_label_coverage_ratio": coverage_ratio,
        "label_limit": label_limit,
        "label_count": len(label_rows),
        "label_total_count_in_sample": len(label_rows) + (1 if label_truncated else 0),
        "label_truncated": label_truncated,
        "label_kind_counts": dict(sorted(label_kind_counts.items())),
        "label_value_counts": dict(sorted(label_value_counts.items())),
        "missing_holdout_label_entries": missing_entries,
        "manifest_summary": {
            "manifest_entry_count": manifest.get("manifest_entry_count"),
            "manifest_entry_truncated": manifest.get("manifest_entry_truncated"),
            "split_counts": manifest.get("split_counts"),
            "label_requirement_counts": manifest.get("label_requirement_counts"),
        },
        "holdout_policy": {
            "split_source": "deterministic_sha256_mod_5_holdout",
            "label_source": "generated_learning_sample_labels",
            "removed_ledger_table_query": False if _is_sqlalchemy_session(db) else None,
            "raw_sample_materialized": False,
            "raw_url_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
        },
        "limitations": [
            "read_only_holdout_label_readiness_profile",
            "compact_label_coverage_only",
            "bounded_recent_manifest_entries",
            "bounded_label_rows",
            "not_holdout_dataset_store",
            "not_raw_sample_warehouse",
            "not_label_studio_task_exporter",
            "not_offline_replay_executor",
            "not_training_job",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
        **(
            {
                "ledger_status": "skipped_removed_ledger",
                "removed_table": "generated_learning_sample_labels",
                "removed_ledger_table_query": False,
            }
            if _is_sqlalchemy_session(db)
            else {}
        ),
    }


def _learning_label_studio_task_export_profile(
    db: Session,
    run_summaries: list[dict[str, object]],
    *,
    label_limit: int,
    split: str | None = None,
    label_status: str | None = "recorded",
) -> dict[str, object]:
    split_filter = _optional_learning_sample_split(split)
    status_filter = _optional_learning_sample_label_status(label_status)
    manifest = _generated_learning_sample_manifest_profile(run_summaries)
    manifest_entries = [
        item
        for item in manifest.get("manifest_entries", [])
        if isinstance(item, dict) and (split_filter is None or item.get("split") == split_filter)
    ]
    if _is_sqlalchemy_session(db):
        label_rows = []
    else:
        label_query = db.query(GeneratedLearningSampleLabel)
        if split_filter is not None:
            label_query = label_query.filter(GeneratedLearningSampleLabel.split == split_filter)
        if status_filter is not None:
            label_query = label_query.filter(GeneratedLearningSampleLabel.label_status == status_filter)
        label_rows = label_query.order_by(GeneratedLearningSampleLabel.created_at.desc()).limit(label_limit + 1).all()
    label_truncated = len(label_rows) > label_limit
    label_rows = label_rows[:label_limit]
    labels_by_sample: dict[str, list[GeneratedLearningSampleLabel]] = defaultdict(list)
    for row in label_rows:
        sample_hash = getattr(row, "sample_key_hash_prefix", None)
        if isinstance(sample_hash, str) and sample_hash:
            labels_by_sample[sample_hash].append(row)
    task_entries = [
        _learning_label_studio_task_export_entry(item, labels_by_sample.get(str(item.get("sample_key_hash_prefix")), []))
        for item in manifest_entries
    ]
    split_counts: Counter[str] = Counter(str(item.get("split", "unknown") or "unknown") for item in task_entries)
    task_status_counts: Counter[str] = Counter(
        str(item.get("label_task_status", "unknown") or "unknown") for item in task_entries
    )
    existing_label_kind_counts: Counter[str] = Counter()
    for item in task_entries:
        for kind in item.get("existing_label_kinds", []):
            existing_label_kind_counts[str(kind)] += 1
    return {
        "profile": GENERATED_LEARNING_LABEL_STUDIO_TASK_EXPORT_PROFILE,
        "source": "learning_sample_manifest_profile_and_generated_learning_sample_labels",
        "split_filter": split_filter,
        "label_status_filter": status_filter,
        "task_count": len(task_entries),
        "task_total_count_in_sample": len(task_entries),
        "task_truncated": bool(manifest.get("manifest_entry_truncated")),
        "label_limit": label_limit,
        "label_count": len(label_rows),
        "label_total_count_in_sample": len(label_rows) + (1 if label_truncated else 0),
        "label_truncated": label_truncated,
        "split_counts": dict(sorted(split_counts.items())),
        "label_task_status_counts": dict(sorted(task_status_counts.items())),
        "existing_label_kind_counts": dict(sorted(existing_label_kind_counts.items())),
        "task_entries": task_entries,
        "label_studio_contract": {
            "profile": "label-studio-inspired-generated-learning-task-export-contract-v1",
            "task_id_source": "sample_key_hash_prefix_plus_evidence_schema_version",
            "task_data_shape": "compact_sample_metadata_only",
            "label_config_required": True,
            "external_sample_lookup_required": True,
            "raw_url_exported": False,
            "raw_text_exported": False,
            "raw_field_values_exported": False,
            "raw_prompt_exported": False,
            "raw_completion_exported": False,
            "reviewer_identity_exported": False,
            "removed_ledger_table_query": False if _is_sqlalchemy_session(db) else None,
        },
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "reviewer_identity_returned": False,
        "limitations": [
            "bounded_label_studio_task_export_profile",
            "compact_sample_metadata_only",
            "external_sample_lookup_required",
            "not_label_studio_api_sync",
            "not_training_sample_table",
            "not_raw_sample_warehouse",
            "not_holdout_dataset_store",
            "not_training_job",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
        **(
            {
                "ledger_status": "skipped_removed_ledger",
                "removed_table": "generated_learning_sample_labels",
                "removed_ledger_table_query": False,
            }
            if _is_sqlalchemy_session(db)
            else {}
        ),
    }


def _learning_label_studio_task_export_entry(
    manifest_entry: dict[str, object],
    label_rows: list[GeneratedLearningSampleLabel],
) -> dict[str, object]:
    sample_hash = str(manifest_entry.get("sample_key_hash_prefix") or "")
    evidence_schema_version = str(manifest_entry.get("evidence_schema_version") or "generated-learning-export-row-v1")
    task_key = f"generated-learning-label-studio-task:{sample_hash}:{evidence_schema_version}"
    existing_label_kinds = sorted(
        {
            str(getattr(row, "label_kind", "unknown") or "unknown")
            for row in label_rows
        }
    )
    existing_label_values = sorted(
        {
            str(getattr(row, "label_value", "unknown") or "unknown")
            for row in label_rows
        }
    )
    label_task_status = "already_labeled" if label_rows else "needs_label"
    requirements = (
        manifest_entry.get("label_requirements")
        if isinstance(manifest_entry.get("label_requirements"), dict)
        else {}
    )
    return {
        "profile": "label-studio-inspired-generated-learning-task-export-entry-v1",
        "task_id_hash_prefix": hashlib.sha256(task_key.encode("utf-8")).hexdigest()[:16],
        "sample_key_hash_prefix": sample_hash,
        "script_id": manifest_entry.get("script_id"),
        "run_id": manifest_entry.get("run_id"),
        "evidence_schema_version": evidence_schema_version,
        "split": manifest_entry.get("split"),
        "label_task_status": label_task_status,
        "existing_label_count": len(label_rows),
        "existing_label_kinds": existing_label_kinds,
        "existing_label_values": existing_label_values,
        "acceptance_status": manifest_entry.get("acceptance_status"),
        "export_readiness_status": manifest_entry.get("export_readiness_status"),
        "learning_priority": manifest_entry.get("learning_priority"),
        "learning_signal_count": manifest_entry.get("learning_signal_count"),
        "recommended_focus_count": manifest_entry.get("recommended_focus_count"),
        "label_requirements": requirements,
        "data": {
            "sample_key_hash_prefix": sample_hash,
            "script_id": manifest_entry.get("script_id"),
            "run_id": manifest_entry.get("run_id"),
            "split": manifest_entry.get("split"),
            "learning_priority": manifest_entry.get("learning_priority"),
            "export_readiness_status": manifest_entry.get("export_readiness_status"),
            "label_requirements": requirements,
        },
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
        "reviewer_identity_returned": False,
    }


def _learning_holdout_dataset_package_profile(
    db: Session,
    run_summaries: list[dict[str, object]],
    *,
    label_limit: int,
    min_label_coverage_ratio: float,
) -> dict[str, object]:
    required_coverage = _required_ratio_value(
        min_label_coverage_ratio,
        field_name="min_label_coverage_ratio",
    )
    manifest = _generated_learning_sample_manifest_profile(run_summaries)
    holdout_entries = [
        item
        for item in manifest.get("manifest_entries", [])
        if isinstance(item, dict) and item.get("split") == "holdout"
    ]
    if _is_sqlalchemy_session(db):
        label_rows = []
    else:
        label_rows = (
            db.query(GeneratedLearningSampleLabel)
            .filter(GeneratedLearningSampleLabel.split == "holdout")
            .filter(GeneratedLearningSampleLabel.label_status == "recorded")
            .order_by(GeneratedLearningSampleLabel.created_at.desc())
            .limit(label_limit + 1)
            .all()
        )
    label_truncated = len(label_rows) > label_limit
    label_rows = label_rows[:label_limit]
    labels_by_sample: dict[str, list[GeneratedLearningSampleLabel]] = defaultdict(list)
    for row in label_rows:
        sample_hash = getattr(row, "sample_key_hash_prefix", None)
        if isinstance(sample_hash, str) and sample_hash:
            labels_by_sample[sample_hash].append(row)
    dataset_rows = [
        _learning_holdout_dataset_package_row(item, labels_by_sample.get(str(item.get("sample_key_hash_prefix")), []))
        for item in holdout_entries
    ]
    labeled_rows = [item for item in dataset_rows if item.get("label_count", 0)]
    holdout_count = len(dataset_rows)
    labeled_count = len(labeled_rows)
    coverage_ratio = round(labeled_count / holdout_count, 4) if holdout_count else 0.0
    if holdout_count == 0:
        package_status = "no_holdout_samples"
    elif coverage_ratio >= required_coverage:
        package_status = "package_ready"
    elif labeled_count:
        package_status = "partial_label_coverage"
    else:
        package_status = "missing_labels"
    dataset_key_payload = {
        "profile": GENERATED_LEARNING_HOLDOUT_DATASET_PACKAGE_PROFILE,
        "sample_hashes": [item.get("sample_key_hash_prefix") for item in dataset_rows],
        "label_hashes": [item.get("label_fingerprint_hash_prefix") for item in dataset_rows],
        "min_label_coverage_ratio": required_coverage,
    }
    dataset_id_hash_prefix = hashlib.sha256(
        json.dumps(dataset_key_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    label_kind_counts: Counter[str] = Counter()
    label_value_counts: Counter[str] = Counter()
    for item in dataset_rows:
        for kind in item.get("label_kinds", []):
            label_kind_counts[str(kind)] += 1
        for value in item.get("label_values", []):
            label_value_counts[str(value)] += 1
    return {
        "profile": GENERATED_LEARNING_HOLDOUT_DATASET_PACKAGE_PROFILE,
        "source": "learning_sample_manifest_profile_and_generated_learning_sample_labels",
        "dataset_id_hash_prefix": dataset_id_hash_prefix,
        "package_status": package_status,
        "min_label_coverage_ratio": required_coverage,
        "holdout_sample_count": holdout_count,
        "labeled_holdout_sample_count": labeled_count,
        "missing_holdout_label_count": max(holdout_count - labeled_count, 0),
        "holdout_label_coverage_ratio": coverage_ratio,
        "dataset_row_count": len(dataset_rows),
        "dataset_row_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "dataset_rows": dataset_rows[:SCORECARD_PROFILE_ITEM_LIMIT],
        "dataset_row_truncated": len(dataset_rows) > SCORECARD_PROFILE_ITEM_LIMIT,
        "label_limit": label_limit,
        "label_count": len(label_rows),
        "label_total_count_in_sample": len(label_rows) + (1 if label_truncated else 0),
        "label_truncated": label_truncated,
        "label_kind_counts": dict(sorted(label_kind_counts.items())),
        "label_value_counts": dict(sorted(label_value_counts.items())),
        "dataset_contract": {
            "profile": "mlflow-delta-inspired-generated-learning-holdout-dataset-package-contract-v1",
            "dataset_identity": "hash_of_holdout_sample_hashes_and_label_fingerprints",
            "row_shape": "compact_holdout_sample_label_metadata",
            "split_source": "deterministic_sha256_mod_5_holdout",
            "label_source": "generated_learning_sample_labels",
            "raw_sample_materialized": False,
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_values_persisted": False,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
            "removed_ledger_table_query": False if _is_sqlalchemy_session(db) else None,
        },
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "limitations": [
            "compact_holdout_dataset_package_profile",
            "bounded_recent_manifest_entries",
            "bounded_label_rows",
            "not_holdout_dataset_store",
            "not_raw_sample_warehouse",
            "not_offline_replay_executor",
            "not_training_job",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
        **(
            {
                "ledger_status": "skipped_removed_ledger",
                "removed_table": "generated_learning_sample_labels",
                "removed_ledger_table_query": False,
            }
            if _is_sqlalchemy_session(db)
            else {}
        ),
    }


def _learning_holdout_dataset_package_row(
    manifest_entry: dict[str, object],
    label_rows: list[GeneratedLearningSampleLabel],
) -> dict[str, object]:
    sample_hash = str(manifest_entry.get("sample_key_hash_prefix") or "")
    labels = [_serialize_learning_sample_label(row) for row in label_rows]
    label_fingerprint_payload = [
        {
            "label_key_hash_prefix": item.get("label_key_hash_prefix"),
            "label_kind": item.get("label_kind"),
            "label_value": item.get("label_value"),
            "label_status": item.get("label_status"),
            "confidence_bucket": item.get("confidence_bucket"),
        }
        for item in labels
    ]
    label_fingerprint_hash_prefix = hashlib.sha256(
        json.dumps(label_fingerprint_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "profile": "mlflow-delta-inspired-generated-learning-holdout-dataset-row-v1",
        "sample_key_hash_prefix": sample_hash,
        "script_id": manifest_entry.get("script_id"),
        "run_id": manifest_entry.get("run_id"),
        "evidence_schema_version": manifest_entry.get("evidence_schema_version"),
        "split": manifest_entry.get("split"),
        "label_count": len(labels),
        "label_kinds": sorted({str(item.get("label_kind")) for item in labels if item.get("label_kind")}),
        "label_values": sorted({str(item.get("label_value")) for item in labels if item.get("label_value")}),
        "label_fingerprint_hash_prefix": label_fingerprint_hash_prefix,
        "learning_priority": manifest_entry.get("learning_priority"),
        "export_readiness_status": manifest_entry.get("export_readiness_status"),
        "learning_signal_count": manifest_entry.get("learning_signal_count"),
        "recommended_focus_count": manifest_entry.get("recommended_focus_count"),
        "label_requirements": (
            manifest_entry.get("label_requirements")
            if isinstance(manifest_entry.get("label_requirements"), dict)
            else {}
        ),
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }


def _record_learning_snapshot_manifest(
    db: Session,
    *,
    snapshot_id: str,
    export_window: str,
    shard_id: int,
    evidence_schema_version: str,
    producer_version: str,
    manifest_digest_prefix: str,
    source_run_watermark: int = 0,
    source_label_watermark: int = 0,
    row_count: int = 0,
    training_row_count: int = 0,
    holdout_row_count: int = 0,
    labeled_holdout_row_count: int = 0,
    byte_count: int = 0,
    content_digest_prefix: str | None = None,
    input_profile_digest_prefix: str | None = None,
    manifest_status: str = "recorded",
    manifest_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    snapshot_value = _required_compact_text(snapshot_id, field_name="snapshot_id", max_length=96).lower()
    export_window_value = _required_compact_text(export_window, field_name="export_window", max_length=64).lower()
    if isinstance(shard_id, bool) or not isinstance(shard_id, int) or shard_id < 0:
        raise ValueError("shard_id must be a non-negative integer")
    schema_version = _required_compact_text(
        evidence_schema_version,
        field_name="evidence_schema_version",
        max_length=96,
    )
    producer = _required_compact_text(producer_version, field_name="producer_version", max_length=96)
    status = _required_learning_snapshot_manifest_status(manifest_status)
    manifest_digest = _required_hash_prefix(manifest_digest_prefix, field_name="manifest_digest_prefix")
    content_digest = _optional_hash_prefix(content_digest_prefix, field_name="content_digest_prefix")
    input_digest = _optional_hash_prefix(input_profile_digest_prefix, field_name="input_profile_digest_prefix")
    source_run_watermark_value = _required_non_negative_int(
        source_run_watermark,
        field_name="source_run_watermark",
    )
    source_label_watermark_value = _required_non_negative_int(
        source_label_watermark,
        field_name="source_label_watermark",
    )
    row_count_value = _required_non_negative_int(row_count, field_name="row_count")
    training_row_count_value = _required_non_negative_int(training_row_count, field_name="training_row_count")
    holdout_row_count_value = _required_non_negative_int(holdout_row_count, field_name="holdout_row_count")
    labeled_holdout_row_count_value = _required_non_negative_int(
        labeled_holdout_row_count,
        field_name="labeled_holdout_row_count",
    )
    byte_count_value = _required_non_negative_int(byte_count, field_name="byte_count")
    metadata = _sanitize_learning_snapshot_manifest_metadata(manifest_metadata)
    manifest_run_key = _learning_snapshot_manifest_key(
        snapshot_id=snapshot_value,
        export_window=export_window_value,
        shard_id=shard_id,
        evidence_schema_version=schema_version,
        producer_version=producer,
        manifest_digest_prefix=manifest_digest,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_MANIFEST_RECORD_PROFILE,
            "record_status": "not_persisted_removed_ledger",
            "inserted_manifest_count": 0,
            "already_recorded_manifest_count": 0,
            "manifest_run_key_hash_prefix": hashlib.sha256(manifest_run_key.encode("utf-8")).hexdigest()[:16],
            "snapshot_id": snapshot_value,
            "export_window": export_window_value,
            "shard_id": shard_id,
            "manifest_status": status,
            "row_count": row_count_value,
            "training_row_count": training_row_count_value,
            "holdout_row_count": holdout_row_count_value,
            "labeled_holdout_row_count": labeled_holdout_row_count_value,
            "byte_count": byte_count_value,
            "removed_table": "generated_learning_snapshot_manifests",
            "removed_ledger_table_query": False,
            "manifest": None,
            "manifest_contract": _learning_snapshot_manifest_contract(),
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_snapshot_manifest_ledger_not_persisted",
                "idempotent_manifest_run_key",
                "not_runtime_export_job",
                "not_raw_sample_warehouse",
                "not_delta_table",
                "not_lineage_server",
                "not_training_job",
                "not_model_registry",
            ],
        }
    existing = (
        db.query(GeneratedLearningSnapshotManifest)
        .filter(GeneratedLearningSnapshotManifest.manifest_run_key == manifest_run_key)
        .first()
    )
    inserted = False
    row = existing
    if row is None:
        row = GeneratedLearningSnapshotManifest(
            manifest_run_key=manifest_run_key,
            snapshot_id=snapshot_value,
            export_window=export_window_value,
            shard_id=shard_id,
            evidence_schema_version=schema_version,
            producer_version=producer,
            manifest_status=status,
            source_run_watermark=source_run_watermark_value,
            source_label_watermark=source_label_watermark_value,
            row_count=row_count_value,
            training_row_count=training_row_count_value,
            holdout_row_count=holdout_row_count_value,
            labeled_holdout_row_count=labeled_holdout_row_count_value,
            byte_count=byte_count_value,
            manifest_digest_prefix=manifest_digest,
            content_digest_prefix=content_digest,
            input_profile_digest_prefix=input_digest,
            manifest_json={
                "profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-compact-v1",
                "manifest_metadata": metadata,
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_values_persisted": False,
                "raw_script_source_persisted": False,
                "raw_prompt_persisted": False,
                "raw_completion_persisted": False,
            },
        )
        db.add(row)
        inserted = True
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_MANIFEST_RECORD_PROFILE,
        "record_status": "inserted" if inserted else "existing",
        "inserted_manifest_count": 1 if inserted else 0,
        "already_recorded_manifest_count": 0 if inserted else 1,
        "manifest": _serialize_learning_snapshot_manifest(row),
        "manifest_contract": _learning_snapshot_manifest_contract(),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_learning_snapshot_manifest_ledger_write",
            "idempotent_manifest_run_key",
            "not_runtime_export_job",
            "not_raw_sample_warehouse",
            "not_delta_table",
            "not_lineage_server",
            "not_training_job",
            "not_model_registry",
        ],
    }


def _learning_snapshot_manifest_profile(
    db: Session,
    *,
    limit: int,
    manifest_status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    status_filter = _optional_learning_snapshot_manifest_status(manifest_status)
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_MANIFEST_PROFILE,
            "manifest_source": "generated_learning_snapshot_manifests",
            "authoritative_learning_snapshot_manifest_ledger": False,
            "manifest_status_filter": status_filter,
            "manifest_limit": limit,
            "manifest_count": 0,
            "manifest_total_count_in_sample": 0,
            "manifest_truncated": False,
            "manifest_status_counts": {"skipped_removed_ledger": 1},
            "snapshot_counts": {},
            "total_row_count": 0,
            "total_training_row_count": 0,
            "total_holdout_row_count": 0,
            "total_labeled_holdout_row_count": 0,
            "total_byte_count": 0,
            "manifests": [],
            "manifest_contract": _learning_snapshot_manifest_contract(),
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_learning_snapshot_manifests",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_snapshot_manifest_ledger_unavailable",
                "compact_manifest_metadata_only",
                "not_runtime_export_job",
                "not_raw_sample_warehouse",
                "not_delta_table",
                "not_lineage_server",
                "not_training_job",
                "not_model_registry",
            ],
        }
    query = db.query(GeneratedLearningSnapshotManifest)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSnapshotManifest.manifest_status == status_filter)
    rows = query.order_by(GeneratedLearningSnapshotManifest.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: Counter[str] = Counter(str(getattr(row, "manifest_status", "unknown") or "unknown") for row in rows)
    snapshot_counts: Counter[str] = Counter(str(getattr(row, "snapshot_id", "unknown") or "unknown") for row in rows)
    total_row_count = sum(_non_negative_int(getattr(row, "row_count", 0)) for row in rows)
    total_training_row_count = sum(_non_negative_int(getattr(row, "training_row_count", 0)) for row in rows)
    total_holdout_row_count = sum(_non_negative_int(getattr(row, "holdout_row_count", 0)) for row in rows)
    total_labeled_holdout_row_count = sum(
        _non_negative_int(getattr(row, "labeled_holdout_row_count", 0))
        for row in rows
    )
    total_byte_count = sum(_non_negative_int(getattr(row, "byte_count", 0)) for row in rows)
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_MANIFEST_PROFILE,
        "manifest_source": "generated_learning_snapshot_manifests",
        "authoritative_learning_snapshot_manifest_ledger": True,
        "manifest_status_filter": status_filter,
        "manifest_limit": limit,
        "manifest_count": len(rows),
        "manifest_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "manifest_truncated": truncated,
        "manifest_status_counts": dict(sorted(status_counts.items())),
        "snapshot_counts": dict(snapshot_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "total_row_count": total_row_count,
        "total_training_row_count": total_training_row_count,
        "total_holdout_row_count": total_holdout_row_count,
        "total_labeled_holdout_row_count": total_labeled_holdout_row_count,
        "total_byte_count": total_byte_count,
        "manifests": [_serialize_learning_snapshot_manifest(row) for row in rows],
        "manifest_contract": _learning_snapshot_manifest_contract(),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_learning_snapshot_manifest_sample",
            "compact_manifest_metadata_only",
            "not_runtime_export_job",
            "not_raw_sample_warehouse",
            "not_delta_table",
            "not_lineage_server",
            "not_training_job",
            "not_model_registry",
        ],
    }


def _learning_snapshot_manifest_contract() -> dict[str, object]:
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-contract-v1",
        "manifest_model": "versioned_compact_learning_snapshot_manifest",
        "snapshot_key_fields": ["snapshot_id", "export_window", "shard_id", "evidence_schema_version"],
        "lineage_fields": [
            "source_run_watermark",
            "source_label_watermark",
            "producer_version",
            "input_profile_digest_prefix",
        ],
        "statistic_fields": [
            "row_count",
            "training_row_count",
            "holdout_row_count",
            "labeled_holdout_row_count",
            "byte_count",
        ],
        "integrity_fields": ["manifest_digest_prefix", "content_digest_prefix"],
        "raw_url_persisted": False,
        "raw_text_persisted": False,
        "raw_field_values_persisted": False,
        "raw_script_source_persisted": False,
        "raw_prompt_persisted": False,
        "raw_completion_persisted": False,
    }


def _serialize_learning_snapshot_manifest(row: GeneratedLearningSnapshotManifest) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-row-v1",
        "manifest_run_key_hash_prefix": hashlib.sha256(row.manifest_run_key.encode("utf-8")).hexdigest()[:16],
        "snapshot_id": row.snapshot_id,
        "export_window": row.export_window,
        "shard_id": row.shard_id,
        "evidence_schema_version": row.evidence_schema_version,
        "producer_version": row.producer_version,
        "manifest_status": row.manifest_status,
        "source_run_watermark": row.source_run_watermark,
        "source_label_watermark": row.source_label_watermark,
        "row_count": row.row_count,
        "training_row_count": row.training_row_count,
        "holdout_row_count": row.holdout_row_count,
        "labeled_holdout_row_count": row.labeled_holdout_row_count,
        "byte_count": row.byte_count,
        "manifest_digest_prefix": row.manifest_digest_prefix,
        "content_digest_prefix": row.content_digest_prefix,
        "input_profile_digest_prefix": row.input_profile_digest_prefix,
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_script_source_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }


def _learning_snapshot_manifest_key(
    *,
    snapshot_id: str,
    export_window: str,
    shard_id: int,
    evidence_schema_version: str,
    producer_version: str,
    manifest_digest_prefix: str,
) -> str:
    payload = {
        "snapshot_id": snapshot_id,
        "export_window": export_window,
        "shard_id": shard_id,
        "evidence_schema_version": evidence_schema_version,
        "producer_version": producer_version,
        "manifest_digest_prefix": manifest_digest_prefix,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"generated-learning-snapshot-manifest:{digest[:40]}"


def _enqueue_learning_snapshot_export_work_items(
    db: Session,
    *,
    limit: int,
    manifest_status: str = "recorded",
    export_kind: str = "compact_learning_rows",
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    status_filter = _required_learning_snapshot_manifest_status(manifest_status)
    export_kind_value = _required_learning_snapshot_export_kind(export_kind)
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_ENQUEUE_PROFILE,
            "source": "generated_learning_snapshot_manifests",
            "manifest_status_filter": status_filter,
            "export_kind": export_kind_value,
            "manifest_scan_limit": limit,
            "manifest_scanned_count": 0,
            "manifest_scan_truncated": False,
            "inserted_work_item_count": 0,
            "already_enqueued_work_item_count": 0,
            "work_item_profiles": [],
            "enqueue_status": "skipped_removed_ledger",
            "removed_tables": [
                "generated_learning_snapshot_manifests",
                "generated_learning_snapshot_export_work_items",
            ],
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_snapshot_manifest_ledger_unavailable",
                "removed_learning_snapshot_export_work_queue_unavailable",
                "compact_manifest_metadata_only",
                "not_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
                "not_model_registry",
            ],
        }
    manifest_rows = (
        db.query(GeneratedLearningSnapshotManifest)
        .filter(GeneratedLearningSnapshotManifest.manifest_status == status_filter)
        .order_by(GeneratedLearningSnapshotManifest.created_at.desc())
        .limit(limit + 1)
        .all()
    )
    manifest_truncated = len(manifest_rows) > limit
    manifest_rows = manifest_rows[:limit]
    inserted_rows: list[GeneratedLearningSnapshotExportWorkItem] = []
    existing_rows: list[GeneratedLearningSnapshotExportWorkItem] = []
    for manifest in manifest_rows:
        work_item_key = _learning_snapshot_export_work_item_key(
            manifest_run_key=str(getattr(manifest, "manifest_run_key", "")),
            export_kind=export_kind_value,
        )
        existing = (
            db.query(GeneratedLearningSnapshotExportWorkItem)
            .filter(GeneratedLearningSnapshotExportWorkItem.work_item_key == work_item_key)
            .first()
        )
        if existing is not None:
            existing_rows.append(existing)
            continue
        manifest_run_key = str(getattr(manifest, "manifest_run_key", ""))
        manifest_key_hash = hashlib.sha256(manifest_run_key.encode("utf-8")).hexdigest()[:16]
        row = GeneratedLearningSnapshotExportWorkItem(
            work_item_key=work_item_key,
            manifest_id=_int_summary_value(getattr(manifest, "id", None)),
            snapshot_id=str(getattr(manifest, "snapshot_id", "")),
            export_window=str(getattr(manifest, "export_window", "")),
            shard_id=_non_negative_int(getattr(manifest, "shard_id", 0)),
            export_kind=export_kind_value,
            export_status="pending",
            priority_score=_learning_snapshot_export_priority_score(manifest),
            evidence_schema_version=str(getattr(manifest, "evidence_schema_version", "")),
            producer_version=str(getattr(manifest, "producer_version", "")),
            manifest_run_key_hash_prefix=manifest_key_hash,
            manifest_digest_prefix=str(getattr(manifest, "manifest_digest_prefix", "")),
            content_digest_prefix=getattr(manifest, "content_digest_prefix", None),
            source_run_watermark=_non_negative_int(getattr(manifest, "source_run_watermark", 0)),
            source_label_watermark=_non_negative_int(getattr(manifest, "source_label_watermark", 0)),
            row_count=_non_negative_int(getattr(manifest, "row_count", 0)),
            training_row_count=_non_negative_int(getattr(manifest, "training_row_count", 0)),
            holdout_row_count=_non_negative_int(getattr(manifest, "holdout_row_count", 0)),
            labeled_holdout_row_count=_non_negative_int(getattr(manifest, "labeled_holdout_row_count", 0)),
            byte_count=_non_negative_int(getattr(manifest, "byte_count", 0)),
            work_item_json={
                "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-compact-v1",
                "manifest_source": "generated_learning_snapshot_manifests",
                "export_kind": export_kind_value,
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_values_persisted": False,
                "raw_script_source_persisted": False,
                "raw_prompt_persisted": False,
                "raw_completion_persisted": False,
            },
        )
        db.add(row)
        inserted_rows.append(row)
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_ENQUEUE_PROFILE,
        "source": "generated_learning_snapshot_manifests",
        "manifest_status_filter": status_filter,
        "export_kind": export_kind_value,
        "manifest_scan_limit": limit,
        "manifest_scanned_count": len(manifest_rows),
        "manifest_scan_truncated": manifest_truncated,
        "inserted_work_item_count": len(inserted_rows),
        "already_enqueued_work_item_count": len(existing_rows),
        "work_item_profiles": [
            _serialize_learning_snapshot_export_work_item(row)
            for row in [*inserted_rows, *existing_rows][:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "api_key_returned": False,
        "limitations": [
            "export_work_item_enqueue_only",
            "compact_manifest_metadata_only",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
            "not_model_registry",
        ],
    }


def _learning_snapshot_export_work_item_profile(
    db: Session,
    *,
    limit: int,
    export_status: str | None = None,
    snapshot_id: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    status_filter = _optional_learning_snapshot_export_status(export_status)
    snapshot_filter = _optional_compact_text(snapshot_id, max_length=96)
    snapshot_filter = snapshot_filter.lower() if snapshot_filter is not None else None
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_PROFILE,
            "work_item_source": "generated_learning_snapshot_export_work_items",
            "authoritative_learning_snapshot_export_work_queue": False,
            "export_status_filter": status_filter,
            "snapshot_id_filter": snapshot_filter,
            "work_item_limit": limit,
            "work_item_count": 0,
            "work_item_total_count_in_sample": 0,
            "work_item_truncated": False,
            "export_status_counts": {"skipped_removed_queue": 1},
            "export_kind_counts": {},
            "total_row_count": 0,
            "total_byte_count": 0,
            "work_items": [],
            "queue_status": "skipped_removed_queue",
            "removed_table": "generated_learning_snapshot_export_work_items",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_learning_snapshot_export_work_queue_unavailable",
                "compact_manifest_metadata_only",
                "not_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
                "not_model_registry",
            ],
        }
    query = db.query(GeneratedLearningSnapshotExportWorkItem)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportWorkItem.export_status == status_filter)
    if snapshot_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportWorkItem.snapshot_id == snapshot_filter)
    rows = query.order_by(GeneratedLearningSnapshotExportWorkItem.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: Counter[str] = Counter(str(getattr(row, "export_status", "unknown") or "unknown") for row in rows)
    kind_counts: Counter[str] = Counter(str(getattr(row, "export_kind", "unknown") or "unknown") for row in rows)
    total_row_count = sum(_non_negative_int(getattr(row, "row_count", 0)) for row in rows)
    total_byte_count = sum(_non_negative_int(getattr(row, "byte_count", 0)) for row in rows)
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_PROFILE,
        "work_item_source": "generated_learning_snapshot_export_work_items",
        "authoritative_learning_snapshot_export_work_queue": True,
        "export_status_filter": status_filter,
        "snapshot_id_filter": snapshot_filter,
        "work_item_limit": limit,
        "work_item_count": len(rows),
        "work_item_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "work_item_truncated": truncated,
        "export_status_counts": dict(sorted(status_counts.items())),
        "export_kind_counts": dict(sorted(kind_counts.items())),
        "total_row_count": total_row_count,
        "total_byte_count": total_byte_count,
        "work_items": [_serialize_learning_snapshot_export_work_item(row) for row in rows],
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_learning_snapshot_export_work_item_sample",
            "compact_manifest_metadata_only",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
            "not_model_registry",
        ],
    }


def _learning_snapshot_export_work_item_key(*, manifest_run_key: str, export_kind: str) -> str:
    payload = {
        "manifest_run_key": manifest_run_key,
        "export_kind": export_kind,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"generated-learning-snapshot-export-work-item:{digest[:40]}"


def _learning_snapshot_export_priority_score(row: GeneratedLearningSnapshotManifest) -> int:
    row_count = _non_negative_int(getattr(row, "row_count", 0))
    holdout_count = _non_negative_int(getattr(row, "holdout_row_count", 0))
    labeled_holdout_count = _non_negative_int(getattr(row, "labeled_holdout_row_count", 0))
    coverage_bonus = 25 if holdout_count > 0 and labeled_holdout_count >= holdout_count else 0
    size_score = min(row_count // 1000, 100)
    return int(size_score + coverage_bonus)


def _serialize_learning_snapshot_export_work_item(
    row: GeneratedLearningSnapshotExportWorkItem,
) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    claimed_at = getattr(row, "claimed_at", None)
    claim_expires_at = getattr(row, "claim_expires_at", None)
    last_heartbeat_at = getattr(row, "last_heartbeat_at", None)
    completed_at = getattr(row, "completed_at", None)
    return {
        "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-row-v1",
        "work_item_key_hash_prefix": hashlib.sha256(row.work_item_key.encode("utf-8")).hexdigest()[:16],
        "manifest_run_key_hash_prefix": row.manifest_run_key_hash_prefix,
        "snapshot_id": row.snapshot_id,
        "export_window": row.export_window,
        "shard_id": row.shard_id,
        "export_kind": row.export_kind,
        "export_status": row.export_status,
        "priority_score": row.priority_score,
        "evidence_schema_version": row.evidence_schema_version,
        "producer_version": row.producer_version,
        "manifest_digest_prefix": row.manifest_digest_prefix,
        "content_digest_prefix": row.content_digest_prefix,
        "source_run_watermark": row.source_run_watermark,
        "source_label_watermark": row.source_label_watermark,
        "row_count": row.row_count,
        "training_row_count": row.training_row_count,
        "holdout_row_count": row.holdout_row_count,
        "labeled_holdout_row_count": row.labeled_holdout_row_count,
        "byte_count": row.byte_count,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(getattr(row, "worker_id", None)),
        "claim_token_hash_prefix": getattr(row, "claim_token_hash_prefix", None),
        "claimed_at": claimed_at.isoformat() if isinstance(claimed_at, datetime) else None,
        "claim_expires_at": claim_expires_at.isoformat() if isinstance(claim_expires_at, datetime) else None,
        "last_heartbeat_at": last_heartbeat_at.isoformat() if isinstance(last_heartbeat_at, datetime) else None,
        "completed_at": completed_at.isoformat() if isinstance(completed_at, datetime) else None,
        "attempt_count": _non_negative_int(getattr(row, "attempt_count", 0)),
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_script_source_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }


def _claim_next_learning_snapshot_export_work_item(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
    claim_now = now or datetime.now(timezone.utc)
    claim_expires_at = claim_now + timedelta(seconds=timeout_seconds)
    if _is_sqlalchemy_session(db):
        return _learning_snapshot_export_claim_next_response(
            row=None,
            claim_next_result="skipped_removed_queue",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            claim_expires_at=claim_expires_at,
        )
    query = (
        db.query(GeneratedLearningSnapshotExportWorkItem)
        .filter(GeneratedLearningSnapshotExportWorkItem.export_status == "pending")
        .order_by(
            GeneratedLearningSnapshotExportWorkItem.priority_score.desc(),
            GeneratedLearningSnapshotExportWorkItem.created_at.asc(),
            GeneratedLearningSnapshotExportWorkItem.id.asc(),
        )
        .limit(1)
    )
    with_for_update = getattr(query, "with_for_update", None)
    if callable(with_for_update):
        query = with_for_update()
    rows = query.all()
    row = rows[0] if rows else None
    if row is None:
        return _learning_snapshot_export_claim_next_response(
            row=None,
            claim_next_result="no_pending_work_item",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            claim_expires_at=claim_expires_at,
        )
    claim_token = secrets.token_urlsafe(32)
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    claim_token_hash_prefix = claim_token_hash[:16]
    row.export_status = "claimed"
    row.worker_id = normalized_worker_id
    row.claim_token_hash = claim_token_hash
    row.claim_token_hash_prefix = claim_token_hash_prefix
    row.claimed_at = claim_now
    row.claim_expires_at = claim_expires_at
    row.last_heartbeat_at = None
    row.attempt_count = (_int_summary_value(getattr(row, "attempt_count", None)) or 0) + 1
    existing_json = getattr(row, "work_item_json", None)
    if not isinstance(existing_json, dict):
        existing_json = {}
    row.work_item_json = {
        **existing_json,
        "claim_profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_CLAIM_NEXT_PROFILE,
        "claimed_at": claim_now.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "attempt_count": row.attempt_count,
        "snapshot_writer_executed": False,
    }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _learning_snapshot_export_claim_next_response(
        row=row,
        claim_next_result="claimed",
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=timeout_seconds,
        claim_token=claim_token,
        claim_token_hash_prefix=claim_token_hash_prefix,
        claimed_at=claim_now,
        claim_expires_at=claim_expires_at,
    )


def _learning_snapshot_export_claim_next_response(
    *,
    row: GeneratedLearningSnapshotExportWorkItem | None,
    claim_next_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    claim_expires_at: datetime,
) -> dict[str, object]:
    removed_queue = claim_next_result == "skipped_removed_queue"
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_CLAIM_NEXT_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "claim_next_result": claim_next_result,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(worker_id),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_learning_snapshot_export_work_item(row) if row is not None else None,
        **(
            {
                "queue_status": "skipped_removed_queue",
                "removed_table": "generated_learning_snapshot_export_work_items",
                "removed_ledger_table_query": False,
            }
            if removed_queue
            else {}
        ),
        "execution_policy": {
            "claim_only": True,
            "snapshot_writer_executed": False,
            "raw_sample_bytes_read": False,
            "delta_table_written": False,
            "lineage_server_write": False,
        },
        "limitations": [
            *(["removed_learning_snapshot_export_work_queue_unavailable"] if removed_queue else []),
            "claim_only",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
            "not_model_registry",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
        ],
    }


def _heartbeat_learning_snapshot_export_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    worker_stage: str,
    progress_summary: dict[str, object] | None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    normalized_stage = _required_learning_snapshot_export_worker_stage(worker_stage)
    heartbeat_at = now or datetime.now(timezone.utc)
    row = _learning_snapshot_export_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _learning_snapshot_export_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=heartbeat_at,
    )
    compact_progress = _compact_learning_snapshot_export_progress_summary(progress_summary)
    if guard_result == "ok" and row is not None:
        row.last_heartbeat_at = heartbeat_at
        existing_json = getattr(row, "work_item_json", None)
        if not isinstance(existing_json, dict):
            existing_json = {}
        row.work_item_json = {
            **existing_json,
            "heartbeat_profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_HEARTBEAT_PROFILE,
            "worker_stage": normalized_stage,
            "last_heartbeat_at": heartbeat_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "progress_summary": compact_progress,
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        heartbeat_result = "recorded"
    else:
        heartbeat_result = guard_result
    removed_queue = _is_sqlalchemy_session(db) and row is None
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_HEARTBEAT_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "heartbeat_result": heartbeat_result,
        "work_item_id": work_item_id,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(normalized_worker_id),
        "worker_stage": normalized_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": compact_progress,
        "work_item": _serialize_learning_snapshot_export_work_item(row) if row is not None else None,
        **(
            {
                "queue_status": "skipped_removed_queue",
                "removed_table": "generated_learning_snapshot_export_work_items",
                "removed_ledger_table_query": False,
            }
            if removed_queue
            else {}
        ),
        "claim_token_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "limitations": [
            *(["removed_learning_snapshot_export_work_queue_unavailable"] if removed_queue else []),
            "heartbeat_only",
            "not_claim_renewal",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
        ],
    }


def _complete_learning_snapshot_export_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    completion_status: str,
    completion_summary: dict[str, object] | None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    normalized_status = _required_learning_snapshot_export_completion_status(completion_status)
    completed_at = now or datetime.now(timezone.utc)
    row = _learning_snapshot_export_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _learning_snapshot_export_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=completed_at,
    )
    compact_summary = _compact_learning_snapshot_export_progress_summary(completion_summary)
    if guard_result == "ok" and row is not None:
        row.export_status = normalized_status
        row.completed_at = completed_at
        row.worker_id = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claim_expires_at = None
        existing_json = getattr(row, "work_item_json", None)
        if not isinstance(existing_json, dict):
            existing_json = {}
        row.work_item_json = {
            **existing_json,
            "completion_profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_COMPLETION_PROFILE,
            "completion_status": normalized_status,
            "completed_at": completed_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "completion_summary": compact_summary,
            "snapshot_writer_executed_by_endpoint": False,
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        completion_result = normalized_status
    else:
        completion_result = guard_result
    removed_queue = _is_sqlalchemy_session(db) and row is None
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_COMPLETION_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "completion_result": completion_result,
        "completion_status": normalized_status,
        "work_item_id": work_item_id,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(normalized_worker_id),
        "completed_at": completed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "completion_summary": compact_summary,
        "work_item": _serialize_learning_snapshot_export_work_item(row) if row is not None else None,
        **(
            {
                "queue_status": "skipped_removed_queue",
                "removed_table": "generated_learning_snapshot_export_work_items",
                "removed_ledger_table_query": False,
            }
            if removed_queue
            else {}
        ),
        "claim_token_returned": False,
        "snapshot_writer_executed": False,
        "raw_sample_bytes_read": False,
        "limitations": [
            *(["removed_learning_snapshot_export_work_queue_unavailable"] if removed_queue else []),
            "completion_only",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _reclaim_expired_learning_snapshot_export_work_items(
    db: Session,
    *,
    limit: int,
    max_attempt_count: int,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if isinstance(max_attempt_count, bool) or max_attempt_count < 1 or max_attempt_count > 100:
        raise ValueError("max_attempt_count must be between 1 and 100")
    observed_at = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_RECLAIM_PROFILE,
            "source": "generated_learning_snapshot_export_work_items",
            "observed_at": observed_at.isoformat(),
            "limit": limit,
            "max_attempt_count": max_attempt_count,
            "candidate_claimed_work_item_count": 0,
            "candidate_truncated": False,
            "reclaimed_work_item_count": 0,
            "failed_work_item_count": 0,
            "active_claim_count": 0,
            "reclaimed_work_items": [],
            "failed_work_items": [],
            "reclaim_status": "skipped_removed_queue",
            "removed_table": "generated_learning_snapshot_export_work_items",
            "removed_ledger_table_query": False,
            "snapshot_writer_executed": False,
            "raw_sample_bytes_read": False,
            "limitations": [
                "removed_learning_snapshot_export_work_queue_unavailable",
                "reclaim_only",
                "not_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
            ],
        }
    query = (
        db.query(GeneratedLearningSnapshotExportWorkItem)
        .filter(GeneratedLearningSnapshotExportWorkItem.export_status == "claimed")
        .order_by(
            GeneratedLearningSnapshotExportWorkItem.claim_expires_at.asc(),
            GeneratedLearningSnapshotExportWorkItem.priority_score.desc(),
            GeneratedLearningSnapshotExportWorkItem.id.asc(),
        )
        .limit(limit + 1)
    )
    with_for_update = getattr(query, "with_for_update", None)
    if callable(with_for_update):
        query = with_for_update()
    candidates = query.all()
    truncated = len(candidates) > limit
    candidates = candidates[:limit]
    reclaimed_rows: list[GeneratedLearningSnapshotExportWorkItem] = []
    failed_rows: list[GeneratedLearningSnapshotExportWorkItem] = []
    active_claim_count = 0
    for row in candidates:
        if not _learning_snapshot_export_claim_expired(row, observed_at):
            active_claim_count += 1
            continue
        attempt_count = _int_summary_value(getattr(row, "attempt_count", None)) or 0
        claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        if attempt_count >= max_attempt_count:
            row.export_status = "failed"
            row.completed_at = observed_at
            failed_rows.append(row)
            reclaim_result = "failed_attempts_exhausted"
        else:
            row.export_status = "pending"
            reclaimed_rows.append(row)
            reclaim_result = "reclaimed_to_pending"
        row.worker_id = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claim_expires_at = None
        existing_json = getattr(row, "work_item_json", None)
        if not isinstance(existing_json, dict):
            existing_json = {}
        row.work_item_json = {
            **existing_json,
            "reclaim_profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_RECLAIM_PROFILE,
            "reclaim_result": reclaim_result,
            "reclaimed_at": observed_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "attempt_count": attempt_count,
            "max_attempt_count": max_attempt_count,
            "snapshot_writer_executed_by_endpoint": False,
        }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_RECLAIM_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "observed_at": observed_at.isoformat(),
        "limit": limit,
        "max_attempt_count": max_attempt_count,
        "candidate_claimed_work_item_count": len(candidates) + (1 if truncated else 0),
        "candidate_truncated": truncated,
        "reclaimed_work_item_count": len(reclaimed_rows),
        "failed_work_item_count": len(failed_rows),
        "active_claim_count": active_claim_count,
        "reclaimed_work_items": [
            _serialize_learning_snapshot_export_work_item(row)
            for row in reclaimed_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "failed_work_items": [
            _serialize_learning_snapshot_export_work_item(row)
            for row in failed_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "snapshot_writer_executed": False,
        "raw_sample_bytes_read": False,
        "limitations": [
            "reclaim_only",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _process_claimed_learning_snapshot_export_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    complete: bool,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    processed_at = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _learning_snapshot_export_process_claimed_response(
            row=None,
            process_result="skipped_removed_queue",
            worker_id=normalized_worker_id,
            processed_at=processed_at,
            claim_token_hash_prefix=hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()[:16],
            result_record=None,
            completion_record=None,
            complete=complete,
        )
    row = _learning_snapshot_export_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _learning_snapshot_export_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=processed_at,
    )
    if guard_result != "ok" or row is None:
        return _learning_snapshot_export_process_claimed_response(
            row=row,
            process_result=guard_result,
            worker_id=normalized_worker_id,
            processed_at=processed_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
            result_record=None,
            completion_record=None,
            complete=complete,
        )
    row_count = _non_negative_int(getattr(row, "row_count", 0))
    byte_count = _non_negative_int(getattr(row, "byte_count", 0))
    result_status = "completed" if row_count > 0 else "failed"
    artifact_record = _write_learning_snapshot_export_compact_artifact(
        row,
        work_item_id=work_item_id,
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_status=result_status,
        processed_at=processed_at,
    )
    artifact_digest_prefix = _optional_str(artifact_record.get("artifact_digest_prefix")) or ""
    result_record = _record_learning_snapshot_export_result(
        db,
        row=row,
        worker_id=normalized_worker_id,
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_status=result_status,
        artifact_digest_prefix=artifact_digest_prefix,
        evidence_source="compact_metadata_snapshot_export_processor",
        result_summary={
            "row_count": row_count,
            "training_row_count": _non_negative_int(getattr(row, "training_row_count", 0)),
            "holdout_row_count": _non_negative_int(getattr(row, "holdout_row_count", 0)),
            "labeled_holdout_row_count": _non_negative_int(getattr(row, "labeled_holdout_row_count", 0)),
            "byte_count": byte_count,
            "result_kind": "compact_metadata_snapshot_export",
            "artifact_storage_key_hash_prefix": artifact_record.get("artifact_storage_key_hash_prefix"),
            "artifact_size_bytes": artifact_record.get("artifact_size_bytes"),
        },
        artifact_record=artifact_record,
    )
    completion_record = None
    if complete and result_record.get("record_result") in {"recorded", "existing_result"}:
        completion_record = _complete_learning_snapshot_export_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            completion_status="completed" if result_status == "completed" else "failed",
            completion_summary={
                "row_count": row_count,
                "byte_count": byte_count,
                "result_kind": "compact_metadata_snapshot_export",
                "artifact_digest_prefix": artifact_digest_prefix,
                "artifact_storage_key_hash_prefix": artifact_record.get("artifact_storage_key_hash_prefix"),
            },
            now=processed_at,
        )
    return _learning_snapshot_export_process_claimed_response(
        row=row,
        process_result="metadata_export_completed" if result_status == "completed" else "metadata_export_failed",
        worker_id=normalized_worker_id,
        processed_at=processed_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_record=result_record,
        completion_record=completion_record,
        complete=complete,
    )


def _record_learning_snapshot_export_result(
    db: Session,
    *,
    row: GeneratedLearningSnapshotExportWorkItem,
    worker_id: str,
    claim_token_hash_prefix: str | None,
    result_status: str,
    artifact_digest_prefix: str,
    evidence_source: str,
    result_summary: dict[str, object],
    artifact_record: dict[str, object] | None = None,
) -> dict[str, object]:
    work_item_key = _optional_str(getattr(row, "work_item_key", None))
    work_item_id = _int_summary_value(getattr(row, "id", None)) or 0
    result_key = _learning_snapshot_export_result_key(
        work_item_id=work_item_id,
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_status=result_status,
        artifact_digest_prefix=artifact_digest_prefix,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_RECORD_PROFILE,
            "source": "generated_learning_snapshot_export_results",
            "record_result": "not_persisted_removed_ledger",
            "result": None,
            "work_item": _serialize_learning_snapshot_export_work_item(row),
            "compact_snapshot_artifact_written": False,
            "snapshot_writer_executed": False,
            "raw_sample_bytes_read": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "removed_table": "generated_learning_snapshot_export_results",
            "removed_ledger_table_query": False,
            "result_key_hash_prefix": hashlib.sha256(result_key.encode("utf-8")).hexdigest()[:16],
            "artifact_digest_prefix": artifact_digest_prefix,
            "limitations": [
                "removed_learning_snapshot_export_result_ledger_not_persisted",
                "compact_result_ledger_and_artifact_pointer_only",
                "not_raw_sample_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
            ],
        }
    existing = (
        db.query(GeneratedLearningSnapshotExportResult)
        .filter(GeneratedLearningSnapshotExportResult.result_key == result_key)
        .first()
    )
    if existing is not None:
        return _learning_snapshot_export_result_record_response(
            result_row=existing,
            work_item=row,
            record_result="existing_result",
        )
    result_row = GeneratedLearningSnapshotExportResult(
        result_key=result_key,
        work_item_id=work_item_id,
        work_item_key_hash_prefix=hashlib.sha256(work_item_key.encode("utf-8")).hexdigest()[:16]
        if work_item_key is not None
        else None,
        snapshot_id=_optional_str(getattr(row, "snapshot_id", None)) or "unknown",
        export_window=_optional_str(getattr(row, "export_window", None)) or "unknown",
        shard_id=_non_negative_int(getattr(row, "shard_id", 0)),
        export_kind=_optional_str(getattr(row, "export_kind", None)) or "unknown",
        result_status=result_status,
        row_count=_non_negative_int(getattr(row, "row_count", 0)),
        training_row_count=_non_negative_int(getattr(row, "training_row_count", 0)),
        holdout_row_count=_non_negative_int(getattr(row, "holdout_row_count", 0)),
        labeled_holdout_row_count=_non_negative_int(getattr(row, "labeled_holdout_row_count", 0)),
        byte_count=_non_negative_int(getattr(row, "byte_count", 0)),
        evidence_source=evidence_source,
        artifact_digest_prefix=artifact_digest_prefix,
        artifact_storage_key=_optional_str(artifact_record.get("artifact_storage_key")) if artifact_record else None,
        artifact_storage_key_hash_prefix=_optional_str(artifact_record.get("artifact_storage_key_hash_prefix"))
        if artifact_record
        else None,
        artifact_size_bytes=_non_negative_int(artifact_record.get("artifact_size_bytes", 0)) if artifact_record else 0,
        artifact_content_type=_optional_str(artifact_record.get("artifact_content_type")) if artifact_record else None,
        manifest_digest_prefix=_optional_str(getattr(row, "manifest_digest_prefix", None)),
        worker_id_hash_prefix=_identity_hash_prefix_or_none(worker_id),
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_json={
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_RECORD_PROFILE,
            "result_summary": _compact_learning_snapshot_export_progress_summary(result_summary),
            "artifact_record": _compact_learning_snapshot_export_artifact_record(artifact_record),
            "compact_snapshot_artifact_written": artifact_record is not None,
            "snapshot_writer_executed_by_endpoint": artifact_record is not None,
            "raw_sample_bytes_read_by_endpoint": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "raw_url_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
        },
    )
    db.add(result_row)
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _learning_snapshot_export_result_record_response(
        result_row=result_row,
        work_item=row,
        record_result="recorded",
    )


def _write_learning_snapshot_export_compact_artifact(
    row: GeneratedLearningSnapshotExportWorkItem,
    *,
    work_item_id: int,
    claim_token_hash_prefix: str | None,
    result_status: str,
    processed_at: datetime,
) -> dict[str, object]:
    work_item_key = _optional_str(getattr(row, "work_item_key", None)) or f"work-item:{work_item_id}"
    snapshot_id = _optional_str(getattr(row, "snapshot_id", None)) or "unknown"
    export_window = _optional_str(getattr(row, "export_window", None)) or "unknown"
    shard_id = _non_negative_int(getattr(row, "shard_id", 0))
    artifact_payload = {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1",
        "snapshot_id": snapshot_id,
        "export_window": export_window,
        "shard_id": shard_id,
        "export_kind": _optional_str(getattr(row, "export_kind", None)) or "unknown",
        "result_status": result_status,
        "work_item_id": work_item_id,
        "work_item_key_hash_prefix": hashlib.sha256(work_item_key.encode("utf-8")).hexdigest()[:16],
        "manifest_run_key_hash_prefix": _optional_str(getattr(row, "manifest_run_key_hash_prefix", None)),
        "manifest_digest_prefix": _optional_str(getattr(row, "manifest_digest_prefix", None)),
        "content_digest_prefix": _optional_str(getattr(row, "content_digest_prefix", None)),
        "source_run_watermark": _non_negative_int(getattr(row, "source_run_watermark", 0)),
        "source_label_watermark": _non_negative_int(getattr(row, "source_label_watermark", 0)),
        "row_count": _non_negative_int(getattr(row, "row_count", 0)),
        "training_row_count": _non_negative_int(getattr(row, "training_row_count", 0)),
        "holdout_row_count": _non_negative_int(getattr(row, "holdout_row_count", 0)),
        "labeled_holdout_row_count": _non_negative_int(getattr(row, "labeled_holdout_row_count", 0)),
        "declared_byte_count": _non_negative_int(getattr(row, "byte_count", 0)),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "processed_at": processed_at.isoformat(),
        "raw_url_included": False,
        "raw_text_included": False,
        "raw_field_values_included": False,
        "raw_script_source_included": False,
        "raw_prompt_included": False,
        "raw_completion_included": False,
    }
    artifact_bytes = json.dumps(artifact_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    artifact_digest = hashlib.sha256(artifact_bytes).hexdigest()
    artifact_key = (
        "generated-learning-snapshot-exports/"
        f"{_safe_storage_key_segment(snapshot_id)}/"
        f"{_safe_storage_key_segment(export_window)}/"
        f"shard-{shard_id:06d}/"
        f"{artifact_digest}.json"
    )
    stored = build_artifact_storage().put_bytes(
        artifact_key,
        artifact_bytes,
        content_type="application/json",
    )
    storage_key = str(getattr(stored, "storage_key", artifact_key) or artifact_key)
    stored_hash = str(getattr(stored, "content_hash", artifact_digest) or artifact_digest)
    stored_size = getattr(stored, "size_bytes", len(artifact_bytes))
    artifact_size = stored_size if isinstance(stored_size, int) and stored_size >= 0 else len(artifact_bytes)
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-write-v1",
        "artifact_storage_key": storage_key,
        "artifact_digest_prefix": stored_hash[:16],
        "artifact_storage_key_hash_prefix": hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16],
        "artifact_size_bytes": artifact_size,
        "artifact_content_type": "application/json",
        "payload_schema": "compact_snapshot_metadata_only",
        "raw_sample_bytes_read": False,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "storage_key_returned": False,
    }


def _compact_learning_snapshot_export_artifact_record(value: dict[str, object] | None) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {
        "profile": value.get("profile"),
        "artifact_digest_prefix": value.get("artifact_digest_prefix"),
        "artifact_storage_key_hash_prefix": value.get("artifact_storage_key_hash_prefix"),
        "artifact_size_bytes": value.get("artifact_size_bytes"),
        "artifact_content_type": value.get("artifact_content_type"),
        "payload_schema": value.get("payload_schema"),
        "raw_sample_bytes_read": False,
        "storage_key_returned": False,
    }


def _safe_storage_key_segment(value: object) -> str:
    text = str(value or "unknown").strip().lower()
    chars = [char if char.isalnum() or char in {"-", "_", "."} else "-" for char in text]
    segment = "".join(chars).strip(".-_")
    return segment[:96] or "unknown"


def _learning_snapshot_export_result_record_response(
    *,
    result_row: GeneratedLearningSnapshotExportResult | None,
    work_item: GeneratedLearningSnapshotExportWorkItem | None,
    record_result: str,
) -> dict[str, object]:
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_RECORD_PROFILE,
        "source": "generated_learning_snapshot_export_results",
        "record_result": record_result,
        "result": _serialize_learning_snapshot_export_result(result_row) if result_row is not None else None,
        "work_item": _serialize_learning_snapshot_export_work_item(work_item) if work_item is not None else None,
        "compact_snapshot_artifact_written": _learning_snapshot_export_result_has_artifact(result_row),
        "snapshot_writer_executed": _learning_snapshot_export_result_has_artifact(result_row),
        "raw_sample_bytes_read": False,
        "delta_table_written": False,
        "lineage_server_write": False,
        "limitations": [
            "compact_result_ledger_and_artifact_pointer_only",
            "compact_snapshot_artifact_writer_only",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _learning_snapshot_export_result_has_artifact(row: object | None) -> bool:
    result_json = getattr(row, "result_json", None) if row is not None else None
    if not isinstance(result_json, dict):
        return False
    return isinstance(result_json.get("artifact_record"), dict)


def _learning_snapshot_export_result_record_has_artifact(result_record: dict[str, object] | None) -> bool:
    if not isinstance(result_record, dict):
        return False
    result = result_record.get("result")
    if not isinstance(result, dict):
        return False
    return isinstance(result.get("artifact_record"), dict)


def _learning_snapshot_export_process_claimed_response(
    *,
    row: GeneratedLearningSnapshotExportWorkItem | None,
    process_result: str,
    worker_id: str,
    processed_at: datetime,
    claim_token_hash_prefix: str | None,
    result_record: dict[str, object] | None,
    completion_record: dict[str, object] | None,
    complete: bool,
) -> dict[str, object]:
    removed_queue = process_result == "skipped_removed_queue"
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORK_ITEM_PROCESS_CLAIMED_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "process_result": process_result,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(worker_id),
        "processed_at": processed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "result_record": result_record,
        "completion_record": completion_record,
        "complete_requested": complete,
        "work_item": _serialize_learning_snapshot_export_work_item(row) if row is not None else None,
        **(
            {
                "queue_status": "skipped_removed_queue",
                "removed_table": "generated_learning_snapshot_export_work_items",
                "removed_ledger_table_query": False,
            }
            if removed_queue
            else {}
        ),
        "claim_token_returned": False,
        "compact_snapshot_artifact_written": _learning_snapshot_export_result_record_has_artifact(result_record),
        "snapshot_writer_executed": _learning_snapshot_export_result_record_has_artifact(result_record),
        "raw_sample_bytes_read": False,
        "delta_table_written": False,
        "lineage_server_write": False,
        "execution_policy": {
            "compact_metadata_export_processed": process_result in {"metadata_export_completed", "metadata_export_failed"},
            "compact_snapshot_artifact_written": _learning_snapshot_export_result_record_has_artifact(result_record),
            "snapshot_writer_executed_by_endpoint": _learning_snapshot_export_result_record_has_artifact(result_record),
            "raw_sample_bytes_read_by_endpoint": False,
            "delta_table_written": False,
            "lineage_server_write": False,
        },
        "limitations": [
            *(["removed_learning_snapshot_export_work_queue_unavailable"] if removed_queue else []),
            "compact_metadata_processor_only",
            "compact_snapshot_artifact_writer_only",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _learning_snapshot_export_worker_tick(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int,
    complete: bool,
    now: datetime | None = None,
) -> dict[str, object]:
    tick_at = now or datetime.now(timezone.utc)
    normalized_worker_id = _required_worker_id(worker_id)
    timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
    claim_result = _claim_next_learning_snapshot_export_work_item(
        db,
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=timeout_seconds,
        now=tick_at,
    )
    sanitized_claim_result = _strip_learning_snapshot_export_raw_claim_tokens(claim_result)
    process_result: dict[str, object] | None = None
    worker_tick_result = "no_pending_work_item"
    if claim_result.get("claim_next_result") == "claimed":
        claim_token = _optional_str(claim_result.get("claim_token"))
        work_item_id = _int_summary_value(claim_result.get("work_item_id"))
        if claim_token is not None and work_item_id is not None:
            process_result = _process_claimed_learning_snapshot_export_work_item(
                db,
                work_item_id=work_item_id,
                worker_id=normalized_worker_id,
                claim_token=claim_token,
                complete=complete,
                now=tick_at,
            )
            worker_tick_result = _optional_str(process_result.get("process_result")) or "processed"
        else:
            worker_tick_result = "claimed_without_processable_token"
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_WORKER_TICK_PROFILE,
        "source": "generated_learning_snapshot_export_work_items",
        "worker_tick_result": worker_tick_result,
        "worker_id_hash_prefix": _identity_hash_prefix_or_none(normalized_worker_id),
        "tick_at": tick_at.isoformat(),
        "visibility_timeout_seconds": timeout_seconds,
        "complete_requested": complete,
        "claim_result": sanitized_claim_result,
        "process_result": process_result,
        "claim_token_returned": False,
        "snapshot_writer_executed": False,
        "raw_sample_bytes_read": False,
        "delta_table_written": False,
        "lineage_server_write": False,
        "execution_policy": {
            "single_synchronous_tick": True,
            "claim_next_called": True,
            "process_claimed_called": process_result is not None,
            "raw_claim_token_returned": False,
            "snapshot_writer_executed_by_endpoint": False,
            "raw_sample_bytes_read_by_endpoint": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "training_job_started": False,
        },
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_script_source_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
        "api_key_returned": False,
        "limitations": [
            "single_synchronous_worker_tick",
            "compact_metadata_export_processor",
            "claim_token_not_returned",
            "not_worker_daemon",
            "not_background_heartbeat_loop",
            "compact_snapshot_artifact_writer_only",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _strip_learning_snapshot_export_raw_claim_tokens(value: object) -> object:
    if isinstance(value, dict):
        sanitized: dict[str, object] = {}
        for key, item in value.items():
            if key == "claim_token":
                continue
            sanitized[key] = _strip_learning_snapshot_export_raw_claim_tokens(item)
        return sanitized
    if isinstance(value, list):
        return [_strip_learning_snapshot_export_raw_claim_tokens(item) for item in value]
    return value


def _learning_snapshot_export_result_profile(
    db: Session,
    *,
    limit: int,
    result_status: str | None = None,
    snapshot_id: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    status_filter = _optional_learning_snapshot_export_result_status(result_status)
    snapshot_filter = _optional_compact_text(snapshot_id, max_length=96)
    snapshot_filter = snapshot_filter.lower() if snapshot_filter is not None else None
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_PROFILE,
            "result_source": "generated_learning_snapshot_export_results",
            "authoritative_learning_snapshot_export_result_ledger": False,
            "result_status_filter": status_filter,
            "snapshot_id_filter": snapshot_filter,
            "result_limit": limit,
            "result_count": 0,
            "result_total_count_in_sample": 0,
            "result_truncated": False,
            "result_status_counts": {"skipped_removed_ledger": 1},
            "total_row_count": 0,
            "total_byte_count": 0,
            "compact_snapshot_artifact_count": 0,
            "results": [],
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_learning_snapshot_export_results",
            "removed_ledger_table_query": False,
            "snapshot_writer_executed": False,
            "raw_sample_bytes_read": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "limitations": [
                "removed_learning_snapshot_export_result_ledger_unavailable",
                "bounded_learning_snapshot_export_result_sample",
                "compact_result_metadata_only",
                "not_raw_sample_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
            ],
        }
    query = db.query(GeneratedLearningSnapshotExportResult)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.result_status == status_filter)
    if snapshot_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.snapshot_id == snapshot_filter)
    rows = query.order_by(GeneratedLearningSnapshotExportResult.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: Counter[str] = Counter(str(getattr(row, "result_status", "unknown") or "unknown") for row in rows)
    total_row_count = sum(_non_negative_int(getattr(row, "row_count", 0)) for row in rows)
    total_byte_count = sum(_non_negative_int(getattr(row, "byte_count", 0)) for row in rows)
    compact_artifact_count = sum(1 for row in rows if _learning_snapshot_export_result_has_artifact(row))
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_RESULT_PROFILE,
        "result_source": "generated_learning_snapshot_export_results",
        "authoritative_learning_snapshot_export_result_ledger": True,
        "result_status_filter": status_filter,
        "snapshot_id_filter": snapshot_filter,
        "result_limit": limit,
        "result_count": len(rows),
        "result_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "result_truncated": truncated,
        "result_status_counts": dict(sorted(status_counts.items())),
        "total_row_count": total_row_count,
        "total_byte_count": total_byte_count,
        "compact_snapshot_artifact_count": compact_artifact_count,
        "results": [_serialize_learning_snapshot_export_result(row) for row in rows],
        "snapshot_writer_executed": compact_artifact_count > 0,
        "raw_sample_bytes_read": False,
        "delta_table_written": False,
        "lineage_server_write": False,
        "limitations": [
            "bounded_learning_snapshot_export_result_sample",
            "compact_result_metadata_only",
            "compact_snapshot_artifact_writer_only",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _learning_snapshot_export_artifact_fixity_profile(
    db: Session,
    *,
    limit: int,
    result_status: str | None = None,
    snapshot_id: str | None = None,
    max_artifact_bytes: int,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if isinstance(max_artifact_bytes, bool) or max_artifact_bytes < 1:
        raise ValueError("max_artifact_bytes must be positive")
    status_filter = _optional_learning_snapshot_export_result_status(result_status)
    snapshot_filter = _optional_compact_text(snapshot_id, max_length=96)
    snapshot_filter = snapshot_filter.lower() if snapshot_filter is not None else None
    if _is_sqlalchemy_session(db):
        return {
            "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_ARTIFACT_FIXITY_PROFILE,
            "source": "generated_learning_snapshot_export_results.artifact_storage_key",
            "result_status_filter": status_filter,
            "snapshot_id_filter": snapshot_filter,
            "result_limit": limit,
            "result_count": 0,
            "result_total_count_in_sample": 0,
            "result_truncated": False,
            "max_artifact_bytes": max_artifact_bytes,
            "verified_artifact_count": 0,
            "artifact_verification_status_counts": {"skipped_removed_ledger": 1},
            "artifact_bytes_read_total": 0,
            "artifact_profiles": [],
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_learning_snapshot_export_results",
            "removed_ledger_table_query": False,
            "raw_sample_bytes_read": False,
            "storage_key_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "execution_policy": {
                "bounded_artifact_fixity_profile": True,
                "artifact_bytes_read": False,
                "raw_sample_bytes_read": False,
                "delta_table_written": False,
                "lineage_server_write": False,
                "training_job_started": False,
            },
            "limitations": [
                "removed_learning_snapshot_export_result_ledger_unavailable",
                "bounded_learning_snapshot_export_artifact_fixity_profile",
                "compact_json_artifact_verification",
                "raw_storage_key_not_returned",
                "not_raw_sample_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
            ],
        }
    query = db.query(GeneratedLearningSnapshotExportResult)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.result_status == status_filter)
    if snapshot_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.snapshot_id == snapshot_filter)
    rows = query.order_by(GeneratedLearningSnapshotExportResult.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    storage = build_artifact_storage()
    artifact_profiles = [
        _verify_learning_snapshot_export_compact_artifact(row, storage=storage, max_artifact_bytes=max_artifact_bytes)
        for row in rows
    ]
    status_counts: Counter[str] = Counter(
        str(profile.get("verification_status", "unknown") or "unknown") for profile in artifact_profiles
    )
    bytes_read_total = sum(_non_negative_int(profile.get("bytes_read", 0)) for profile in artifact_profiles)
    verified_count = status_counts.get("verified", 0)
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_EXPORT_ARTIFACT_FIXITY_PROFILE,
        "source": "generated_learning_snapshot_export_results.artifact_storage_key",
        "result_status_filter": status_filter,
        "snapshot_id_filter": snapshot_filter,
        "result_limit": limit,
        "result_count": len(rows),
        "result_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "result_truncated": truncated,
        "max_artifact_bytes": max_artifact_bytes,
        "verified_artifact_count": verified_count,
        "artifact_verification_status_counts": dict(sorted(status_counts.items())),
        "artifact_bytes_read_total": bytes_read_total,
        "artifact_profiles": artifact_profiles,
        "raw_sample_bytes_read": False,
        "storage_key_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "execution_policy": {
            "bounded_artifact_fixity_profile": True,
            "artifact_bytes_read": bytes_read_total > 0,
            "raw_sample_bytes_read": False,
            "delta_table_written": False,
            "lineage_server_write": False,
            "training_job_started": False,
        },
        "limitations": [
            "bounded_learning_snapshot_export_artifact_fixity_profile",
            "compact_json_artifact_verification",
            "raw_storage_key_not_returned",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _record_learning_snapshot_export_artifact_fixity(
    db: Session,
    *,
    limit: int,
    result_status: str | None = None,
    snapshot_id: str | None = None,
    max_artifact_bytes: int,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if isinstance(max_artifact_bytes, bool) or max_artifact_bytes < 1:
        raise ValueError("max_artifact_bytes must be positive")
    status_filter = _optional_learning_snapshot_export_result_status(result_status)
    snapshot_filter = _optional_compact_text(snapshot_id, max_length=96)
    snapshot_filter = snapshot_filter.lower() if snapshot_filter is not None else None
    if _is_sqlalchemy_session(db):
        return {
            "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1",
            "source": "generated_learning_snapshot_export_results.artifact_storage_key",
            "result_status_filter": status_filter,
            "snapshot_id_filter": snapshot_filter,
            "result_limit": limit,
            "result_count": 0,
            "result_total_count_in_sample": 0,
            "result_truncated": False,
            "recorded_fixity_count": 0,
            "artifact_verification_status_counts": {"skipped_removed_ledger": 1},
            "artifact_bytes_read_total": 0,
            "recorded_fixity_profiles": [],
            "record_status": "skipped_removed_ledger",
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_learning_snapshot_export_results",
            "removed_ledger_table_query": False,
            "raw_sample_bytes_read": False,
            "storage_key_returned": False,
            "raw_urls_returned": False,
            "raw_text_returned": False,
            "raw_field_values_returned": False,
            "limitations": [
                "removed_learning_snapshot_export_result_ledger_unavailable",
                "bounded_learning_snapshot_export_artifact_fixity_record",
                "compact_json_artifact_verification",
                "raw_storage_key_not_returned",
                "not_raw_sample_snapshot_writer",
                "not_delta_table",
                "not_lineage_server",
                "not_raw_sample_warehouse",
                "not_training_job",
            ],
        }
    query = db.query(GeneratedLearningSnapshotExportResult)
    if status_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.result_status == status_filter)
    if snapshot_filter is not None:
        query = query.filter(GeneratedLearningSnapshotExportResult.snapshot_id == snapshot_filter)
    rows = query.order_by(GeneratedLearningSnapshotExportResult.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    storage = build_artifact_storage()
    artifact_profiles = [
        _verify_learning_snapshot_export_compact_artifact(row, storage=storage, max_artifact_bytes=max_artifact_bytes)
        for row in rows
    ]
    recorded_profiles: list[dict[str, object]] = []
    for row, profile in zip(rows, artifact_profiles, strict=False):
        evidence = _learning_snapshot_export_artifact_fixity_record_evidence(profile)
        result_json = getattr(row, "result_json", None)
        if not isinstance(result_json, dict):
            result_json = {}
        result_json["artifact_fixity"] = evidence
        row.result_json = result_json
        recorded_profiles.append(evidence)
    if rows:
        db.commit()
    status_counts: Counter[str] = Counter(
        str(profile.get("verification_status", "unknown") or "unknown") for profile in artifact_profiles
    )
    bytes_read_total = sum(_non_negative_int(profile.get("bytes_read", 0)) for profile in artifact_profiles)
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1",
        "source": "generated_learning_snapshot_export_results.artifact_storage_key",
        "result_status_filter": status_filter,
        "snapshot_id_filter": snapshot_filter,
        "result_limit": limit,
        "result_count": len(rows),
        "result_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "result_truncated": truncated,
        "recorded_fixity_count": len(recorded_profiles),
        "artifact_verification_status_counts": dict(sorted(status_counts.items())),
        "artifact_bytes_read_total": bytes_read_total,
        "recorded_fixity_profiles": recorded_profiles,
        "raw_sample_bytes_read": False,
        "storage_key_returned": False,
        "raw_urls_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "limitations": [
            "bounded_learning_snapshot_export_artifact_fixity_record",
            "compact_json_artifact_verification",
            "raw_storage_key_not_returned",
            "not_raw_sample_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_raw_sample_warehouse",
            "not_training_job",
        ],
    }


def _learning_snapshot_export_artifact_fixity_record_evidence(
    profile: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-v1",
        "result_key_hash_prefix": profile.get("result_key_hash_prefix"),
        "snapshot_id": profile.get("snapshot_id"),
        "export_window": profile.get("export_window"),
        "shard_id": profile.get("shard_id"),
        "result_status": profile.get("result_status"),
        "verification_status": profile.get("verification_status"),
        "error_kind": profile.get("error_kind"),
        "artifact_storage_key_hash_prefix": profile.get("artifact_storage_key_hash_prefix"),
        "expected_artifact_digest_prefix": profile.get("expected_artifact_digest_prefix"),
        "actual_artifact_digest_prefix": profile.get("actual_artifact_digest_prefix"),
        "expected_artifact_size_bytes": profile.get("expected_artifact_size_bytes"),
        "actual_artifact_size_bytes": profile.get("actual_artifact_size_bytes"),
        "artifact_schema_status": profile.get("artifact_schema_status"),
        "bytes_read": profile.get("bytes_read"),
        "storage_key_returned": False,
        "raw_sample_bytes_read": False,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
    }


def _verify_learning_snapshot_export_compact_artifact(
    row: GeneratedLearningSnapshotExportResult,
    *,
    storage: object,
    max_artifact_bytes: int,
) -> dict[str, object]:
    storage_key = _optional_str(getattr(row, "artifact_storage_key", None))
    storage_key_hash_prefix = _optional_str(getattr(row, "artifact_storage_key_hash_prefix", None))
    if storage_key_hash_prefix is None and storage_key is not None:
        storage_key_hash_prefix = hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
    expected_digest_prefix = _optional_str(getattr(row, "artifact_digest_prefix", None))
    expected_size = _non_negative_int(getattr(row, "artifact_size_bytes", 0))
    base_profile: dict[str, object] = {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-row-v1",
        "result_key_hash_prefix": hashlib.sha256(str(getattr(row, "result_key", "")).encode("utf-8")).hexdigest()[:16],
        "snapshot_id": _optional_str(getattr(row, "snapshot_id", None)),
        "export_window": _optional_str(getattr(row, "export_window", None)),
        "shard_id": _non_negative_int(getattr(row, "shard_id", 0)),
        "export_kind": _optional_str(getattr(row, "export_kind", None)),
        "result_status": _optional_str(getattr(row, "result_status", None)),
        "artifact_storage_key_hash_prefix": storage_key_hash_prefix,
        "expected_artifact_digest_prefix": expected_digest_prefix,
        "expected_artifact_size_bytes": expected_size,
        "bytes_read": 0,
        "storage_key_returned": False,
        "raw_sample_bytes_read": False,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
    }
    if storage_key is None:
        return {
            **base_profile,
            "verification_status": "missing_artifact_pointer",
            "error_kind": "artifact_storage_key_missing",
        }
    if expected_size > max_artifact_bytes:
        return {
            **base_profile,
            "verification_status": "skipped_too_large",
            "error_kind": "artifact_size_exceeds_max",
        }
    try:
        payload = storage.get_bytes(storage_key)
    except FileNotFoundError:
        return {
            **base_profile,
            "verification_status": "missing_object",
            "error_kind": "storage_object_missing",
        }
    except Exception as exc:  # pragma: no cover - defensive low-cardinality failure path
        return {
            **base_profile,
            "verification_status": "read_error",
            "error_kind": exc.__class__.__name__,
        }
    actual_size = len(payload)
    actual_digest = hashlib.sha256(payload).hexdigest()
    actual_digest_prefix = actual_digest[: len(expected_digest_prefix or actual_digest[:16])]
    schema_status = _learning_snapshot_export_compact_artifact_schema_status(payload, row)
    verification_status = "verified"
    error_kind = None
    if expected_digest_prefix is not None and not actual_digest.startswith(expected_digest_prefix):
        verification_status = "digest_mismatch"
        error_kind = "artifact_digest_mismatch"
    elif expected_size and actual_size != expected_size:
        verification_status = "size_mismatch"
        error_kind = "artifact_size_mismatch"
    elif schema_status != "schema_verified":
        verification_status = "schema_mismatch"
        error_kind = schema_status
    return {
        **base_profile,
        "verification_status": verification_status,
        "error_kind": error_kind,
        "actual_artifact_digest_prefix": actual_digest_prefix,
        "actual_artifact_size_bytes": actual_size,
        "bytes_read": actual_size,
        "artifact_schema_status": schema_status,
    }


def _learning_snapshot_export_compact_artifact_schema_status(
    payload: bytes,
    row: GeneratedLearningSnapshotExportResult,
) -> str:
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except Exception:
        return "artifact_json_invalid"
    if not isinstance(parsed, dict):
        return "artifact_json_not_object"
    if parsed.get("profile") != "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1":
        return "artifact_profile_mismatch"
    if parsed.get("snapshot_id") != getattr(row, "snapshot_id", None):
        return "snapshot_id_mismatch"
    if parsed.get("export_window") != getattr(row, "export_window", None):
        return "export_window_mismatch"
    if _non_negative_int(parsed.get("shard_id", 0)) != _non_negative_int(getattr(row, "shard_id", 0)):
        return "shard_id_mismatch"
    if _non_negative_int(parsed.get("row_count", 0)) != _non_negative_int(getattr(row, "row_count", 0)):
        return "row_count_mismatch"
    if parsed.get("raw_url_included") is not False:
        return "raw_url_flag_mismatch"
    if parsed.get("raw_text_included") is not False:
        return "raw_text_flag_mismatch"
    if parsed.get("raw_field_values_included") is not False:
        return "raw_field_values_flag_mismatch"
    return "schema_verified"


def _learning_snapshot_export_result_key(
    *,
    work_item_id: int,
    claim_token_hash_prefix: str | None,
    result_status: str,
    artifact_digest_prefix: str,
) -> str:
    payload = {
        "work_item_id": work_item_id,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "result_status": result_status,
        "artifact_digest_prefix": artifact_digest_prefix,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"generated-learning-snapshot-export-result:{digest[:40]}"


def _serialize_learning_snapshot_export_result(
    row: GeneratedLearningSnapshotExportResult | None,
) -> dict[str, object] | None:
    if row is None:
        return None
    created_at = getattr(row, "created_at", None)
    return {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-result-row-v1",
        "result_key_hash_prefix": hashlib.sha256(row.result_key.encode("utf-8")).hexdigest()[:16],
        "work_item_key_hash_prefix": row.work_item_key_hash_prefix,
        "snapshot_id": row.snapshot_id,
        "export_window": row.export_window,
        "shard_id": row.shard_id,
        "export_kind": row.export_kind,
        "result_status": row.result_status,
        "row_count": row.row_count,
        "training_row_count": row.training_row_count,
        "holdout_row_count": row.holdout_row_count,
        "labeled_holdout_row_count": row.labeled_holdout_row_count,
        "byte_count": row.byte_count,
        "evidence_source": row.evidence_source,
        "artifact_digest_prefix": row.artifact_digest_prefix,
        "artifact_storage_key_hash_prefix": row.artifact_storage_key_hash_prefix,
        "artifact_size_bytes": _non_negative_int(getattr(row, "artifact_size_bytes", 0)),
        "artifact_content_type": row.artifact_content_type,
        "manifest_digest_prefix": row.manifest_digest_prefix,
        "artifact_record": _compact_learning_snapshot_export_artifact_record(
            row.result_json.get("artifact_record") if isinstance(row.result_json, dict) else None
        ),
        "worker_id_hash_prefix": row.worker_id_hash_prefix,
        "claim_token_hash_prefix": row.claim_token_hash_prefix,
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
        "storage_key_returned": False,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_script_source_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }


def _learning_snapshot_export_work_item_by_id(
    db: Session,
    work_item_id: int,
) -> GeneratedLearningSnapshotExportWorkItem | None:
    if _is_sqlalchemy_session(db):
        return None
    return (
        db.query(GeneratedLearningSnapshotExportWorkItem)
        .filter(GeneratedLearningSnapshotExportWorkItem.id == int(work_item_id))
        .first()
    )


def _learning_snapshot_export_claim_guard(
    row: GeneratedLearningSnapshotExportWorkItem | None,
    *,
    worker_id: str,
    claim_token: str,
    observed_at: datetime,
) -> tuple[str, str | None]:
    if row is None:
        return "work_item_not_found", None
    expected_hash = _optional_str(getattr(row, "claim_token_hash", None))
    provided_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    provided_hash_prefix = provided_hash[:16]
    if getattr(row, "export_status", None) != "claimed":
        return "work_item_not_claimed", provided_hash_prefix
    if getattr(row, "worker_id", None) != worker_id:
        return "worker_mismatch", provided_hash_prefix
    if expected_hash != provided_hash:
        return "claim_token_mismatch", provided_hash_prefix
    if _learning_snapshot_export_claim_expired(row, observed_at):
        return "claim_expired", provided_hash_prefix
    return "ok", provided_hash_prefix


def _learning_snapshot_export_claim_expired(
    row: GeneratedLearningSnapshotExportWorkItem,
    observed_at: datetime,
) -> bool:
    claim_expires_at = getattr(row, "claim_expires_at", None)
    if not isinstance(claim_expires_at, datetime):
        return False
    if claim_expires_at.tzinfo is None:
        claim_expires_at = claim_expires_at.replace(tzinfo=timezone.utc)
    return claim_expires_at <= observed_at


def _learning_sample_label_contract() -> dict[str, object]:
    return {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-label-contract-v1",
        "sample_key_source": "learning_sample_manifest_profile.sample_key_hash_prefix",
        "label_key_hash_returned": True,
        "reviewer_identity_hash_only": True,
        "allowed_splits": ["train", "holdout"],
        "allowed_label_kinds": [
            "acceptance",
            "usefulness",
            "field_quality",
            "selector_quality",
            "topic_relevance",
            "failure_reason",
        ],
        "raw_url_persisted": False,
        "raw_text_persisted": False,
        "raw_field_values_persisted": False,
        "raw_prompt_persisted": False,
        "raw_completion_persisted": False,
    }


def _serialize_learning_sample_label(row: GeneratedLearningSampleLabel) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    return {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-label-row-v1",
        "label_key_hash_prefix": hashlib.sha256(row.label_key.encode("utf-8")).hexdigest()[:16],
        "sample_key_hash_prefix": row.sample_key_hash_prefix,
        "script_id": _int_summary_value(getattr(row, "script_id", None)),
        "run_id": _int_summary_value(getattr(row, "run_id", None)),
        "evidence_schema_version": row.evidence_schema_version,
        "split": row.split,
        "label_kind": row.label_kind,
        "label_value": row.label_value,
        "label_status": row.label_status,
        "confidence_bucket": row.confidence_bucket,
        "source": row.source,
        "reviewer_hash_prefix": row.reviewer_hash_prefix,
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
        "reviewer_identity_returned": False,
    }


def _learning_sample_label_key(
    *,
    sample_key_hash_prefix: str,
    evidence_schema_version: str,
    split: str,
    label_kind: str,
    label_value: str,
    label_status: str,
    source: str,
    reviewer_hash_prefix: str | None,
) -> str:
    payload = {
        "sample_key_hash_prefix": sample_key_hash_prefix,
        "evidence_schema_version": evidence_schema_version,
        "split": split,
        "label_kind": label_kind,
        "label_value": label_value,
        "label_status": label_status,
        "source": source,
        "reviewer_hash_prefix": reviewer_hash_prefix,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"generated-learning-sample-label:{digest[:40]}"


def _monitoring_change_evidence_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    runs_by_script: dict[int, list[dict[str, object]]] = {}
    for run_summary in run_summaries:
        script_id = _int_summary_value(run_summary.get("script_id"))
        run_id = _int_summary_value(run_summary.get("id"))
        if script_id is None or run_id is None:
            continue
        if not _has_monitoring_change_inputs(run_summary):
            continue
        runs_by_script.setdefault(script_id, []).append(run_summary)

    content_change_bucket_counts: dict[str, int] = {}
    saved_information_delta_bucket_counts: dict[str, int] = {}
    schema_validation_delta_bucket_counts: dict[str, int] = {}
    selector_drift_bucket_counts: dict[str, int] = {}
    near_duplicate_rate_bucket_counts: dict[str, int] = {}
    recommended_review_action_counts: dict[str, int] = {}
    evidence_profiles: list[dict[str, object]] = []
    drift_candidate_count = 0

    for script_id, script_runs in runs_by_script.items():
        ordered = sorted(script_runs, key=lambda item: _int_summary_value(item.get("id")) or 0)
        first = ordered[0]
        latest = ordered[-1]
        previous = ordered[-2] if len(ordered) >= 2 else None
        evidence = _monitoring_change_evidence_item(
            script_id,
            first=first,
            previous=previous,
            latest=latest,
            run_count=len(ordered),
        )
        for counter, field in (
            (content_change_bucket_counts, "content_change_bucket"),
            (saved_information_delta_bucket_counts, "saved_information_delta_bucket"),
            (schema_validation_delta_bucket_counts, "schema_validation_delta_bucket"),
            (selector_drift_bucket_counts, "selector_drift_bucket"),
            (near_duplicate_rate_bucket_counts, "near_duplicate_rate_bucket"),
            (recommended_review_action_counts, "recommended_review_action"),
        ):
            _increment_profile_counter(counter, evidence.get(field))
        if evidence.get("recommended_review_action") != "monitor":
            drift_candidate_count += 1
        evidence_profiles.append(evidence)

    review_rank = {
        "repair_selector_drift": 0,
        "tighten_near_duplicate_storage_skip_policy": 1,
        "repair_schema_or_quality_gate": 2,
        "review_saved_information_regression": 3,
        "monitor": 4,
    }
    evidence_profiles.sort(
        key=lambda item: (
            review_rank.get(str(item["recommended_review_action"]), 99),
            -abs(float(item["saved_information_hit_rate_delta"])),
            int(item["script_id"]),
        )
    )
    evidence_profile_total_count = len(evidence_profiles)
    evidence_profile_preview = evidence_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": GENERATED_MONITORING_CHANGE_EVIDENCE_PROFILE,
        "source": "generated_script_runs.compact_monitoring_change_summaries",
        "input_run_count": len(run_summaries),
        "profiled_script_count": len(runs_by_script),
        "multi_run_script_count": sum(1 for runs in runs_by_script.values() if len(runs) >= 2),
        "drift_candidate_count": drift_candidate_count,
        "content_change_bucket_counts": dict(sorted(content_change_bucket_counts.items())),
        "saved_information_delta_bucket_counts": dict(sorted(saved_information_delta_bucket_counts.items())),
        "schema_validation_delta_bucket_counts": dict(sorted(schema_validation_delta_bucket_counts.items())),
        "selector_drift_bucket_counts": dict(sorted(selector_drift_bucket_counts.items())),
        "near_duplicate_rate_bucket_counts": dict(sorted(near_duplicate_rate_bucket_counts.items())),
        "recommended_review_action_counts": dict(sorted(recommended_review_action_counts.items())),
        "evidence_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "evidence_profile_count": len(evidence_profile_preview),
        "evidence_profile_total_count": evidence_profile_total_count,
        "evidence_profile_truncated": evidence_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "evidence_profiles": evidence_profile_preview,
        "change_evidence_policy": {
            "normalization_reference": "changedetection-urlwatch-filter-before-diff",
            "stored_evidence": "bucket_counts_and_bounded_script_profiles",
            "raw_diff_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_evidence_profiles",
            "not_runtime_drift_detector",
            "not_schedule_daemon",
            "not_automation_request_creation",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _has_monitoring_change_inputs(run_summary: dict[str, object]) -> bool:
    return any(
        isinstance(run_summary.get(field), dict)
        for field in (
            "saved_information_summary",
            "validation_outcome_summary",
            "selector_relocation_summary",
        )
    )


def _monitoring_change_evidence_item(
    script_id: int,
    *,
    first: dict[str, object],
    previous: dict[str, object] | None,
    latest: dict[str, object],
    run_count: int,
) -> dict[str, object]:
    baseline = previous or first
    latest_saved = _monitoring_saved_information_metrics(latest)
    baseline_saved = _monitoring_saved_information_metrics(baseline)
    latest_validation = _monitoring_validation_metrics(latest)
    baseline_validation = _monitoring_validation_metrics(baseline)
    latest_selector = _monitoring_selector_metrics(latest)
    baseline_selector = _monitoring_selector_metrics(baseline)
    useful_text_digest_delta = latest_saved["useful_text_digest_count"] - baseline_saved["useful_text_digest_count"]
    saved_information_hit_rate_delta = round(
        latest_saved["saved_information_hit_rate"] - baseline_saved["saved_information_hit_rate"],
        3,
    )
    failed_expectation_delta = (
        latest_validation["failed_expectation_count"] - baseline_validation["failed_expectation_count"]
    )
    selector_drift_delta = latest_selector["selector_drift_count"] - baseline_selector["selector_drift_count"]
    near_duplicate_candidate_delta = (
        latest_saved["near_duplicate_candidate_count"] - baseline_saved["near_duplicate_candidate_count"]
    )
    content_change_bucket = _monitoring_delta_bucket(
        useful_text_digest_delta,
        positive="increased_useful_text_digest",
        negative="decreased_useful_text_digest",
        stable="stable_useful_text_digest",
        insufficient=previous is None,
    )
    saved_delta_bucket = _monitoring_rate_delta_bucket(
        saved_information_hit_rate_delta,
        positive="saved_information_improved",
        negative="saved_information_regressed",
        stable="saved_information_stable",
        insufficient=previous is None,
    )
    schema_delta_bucket = _monitoring_delta_bucket(
        failed_expectation_delta,
        positive="schema_validation_regressed",
        negative="schema_validation_improved",
        stable="schema_validation_stable",
        insufficient=previous is None or not latest_validation["profiled"],
    )
    selector_drift_bucket = _monitoring_delta_bucket(
        selector_drift_delta,
        positive="selector_drift_increased",
        negative="selector_drift_decreased",
        stable="selector_drift_stable",
        insufficient=previous is None or not latest_selector["profiled"],
    )
    near_duplicate_bucket = _monitoring_delta_bucket(
        near_duplicate_candidate_delta,
        positive="near_duplicate_pressure_increased",
        negative="near_duplicate_pressure_decreased",
        stable="near_duplicate_pressure_stable",
        insufficient=previous is None,
    )
    recommended_review_action = _monitoring_recommended_review_action(
        selector_drift_bucket=selector_drift_bucket,
        near_duplicate_bucket=near_duplicate_bucket,
        schema_delta_bucket=schema_delta_bucket,
        saved_delta_bucket=saved_delta_bucket,
    )
    return {
        "script_id": script_id,
        "run_count": run_count,
        "baseline_run_id": _int_summary_value(baseline.get("id")),
        "latest_run_id": _int_summary_value(latest.get("id")),
        "content_change_bucket": content_change_bucket,
        "useful_text_digest_delta": useful_text_digest_delta,
        "saved_information_delta_bucket": saved_delta_bucket,
        "saved_information_hit_rate_delta": saved_information_hit_rate_delta,
        "schema_validation_delta_bucket": schema_delta_bucket,
        "failed_expectation_delta": failed_expectation_delta,
        "selector_drift_bucket": selector_drift_bucket,
        "selector_drift_delta": selector_drift_delta,
        "near_duplicate_rate_bucket": near_duplicate_bucket,
        "near_duplicate_candidate_delta": near_duplicate_candidate_delta,
        "latest_quality_gate_status": latest_validation["quality_gate_status"],
        "recommended_review_action": recommended_review_action,
    }


def _monitoring_saved_information_metrics(run_summary: dict[str, object]) -> dict[str, object]:
    summary = run_summary.get("saved_information_summary")
    if not isinstance(summary, dict):
        return {
            "saved_information_hit_rate": 0.0,
            "useful_text_digest_count": 0,
            "near_duplicate_candidate_count": 0,
        }
    trial_count = _int_summary_value(summary.get("trial_count")) or 0
    result_with_structured_fields_count = _int_summary_value(summary.get("result_with_structured_fields_count")) or 0
    saved_record_count = _int_summary_value(summary.get("saved_record_count")) or 0
    useful_text_digest_count = _int_summary_value(summary.get("useful_text_digest_count")) or 0
    saved_observation_count = min(trial_count, result_with_structured_fields_count + saved_record_count)
    advisory = summary.get("near_duplicate_storage_skip_advisory")
    near_duplicate_candidate_count = 0
    if isinstance(advisory, dict):
        near_duplicate_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
    return {
        "saved_information_hit_rate": round(saved_observation_count / trial_count, 2) if trial_count else 0.0,
        "useful_text_digest_count": useful_text_digest_count,
        "near_duplicate_candidate_count": near_duplicate_candidate_count,
    }


def _monitoring_validation_metrics(run_summary: dict[str, object]) -> dict[str, object]:
    summary = run_summary.get("validation_outcome_summary")
    if not isinstance(summary, dict):
        return {
            "profiled": False,
            "failed_expectation_count": 0,
            "quality_gate_status": None,
        }
    return {
        "profiled": True,
        "failed_expectation_count": _int_summary_value(summary.get("failed_expectation_count")) or 0,
        "quality_gate_status": _optional_str(summary.get("quality_gate_status")),
    }


def _monitoring_selector_metrics(run_summary: dict[str, object]) -> dict[str, object]:
    summary = run_summary.get("selector_relocation_summary")
    if not isinstance(summary, dict):
        return {"profiled": False, "selector_drift_count": 0}
    decision_counts = summary.get("decision_counts")
    drift_count = 0
    if isinstance(decision_counts, dict):
        drift_count += _int_summary_value(decision_counts.get("needs_review")) or 0
        drift_count += _int_summary_value(decision_counts.get("rejected")) or 0
    return {"profiled": True, "selector_drift_count": drift_count}


def _monitoring_delta_bucket(
    delta: int,
    *,
    positive: str,
    negative: str,
    stable: str,
    insufficient: bool,
) -> str:
    if insufficient:
        return "insufficient_history"
    if delta > 0:
        return positive
    if delta < 0:
        return negative
    return stable


def _monitoring_rate_delta_bucket(
    delta: float,
    *,
    positive: str,
    negative: str,
    stable: str,
    insufficient: bool,
) -> str:
    if insufficient:
        return "insufficient_history"
    if delta >= 0.05:
        return positive
    if delta <= -0.05:
        return negative
    return stable


def _monitoring_recommended_review_action(
    *,
    selector_drift_bucket: str,
    near_duplicate_bucket: str,
    schema_delta_bucket: str,
    saved_delta_bucket: str,
) -> str:
    if selector_drift_bucket == "selector_drift_increased":
        return "repair_selector_drift"
    if near_duplicate_bucket == "near_duplicate_pressure_increased":
        return "tighten_near_duplicate_storage_skip_policy"
    if schema_delta_bucket == "schema_validation_regressed":
        return "repair_schema_or_quality_gate"
    if saved_delta_bucket == "saved_information_regressed":
        return "review_saved_information_regression"
    return "monitor"


def _generated_learning_export_capacity_plan(
    *,
    expected_run_count: int,
    average_compact_row_bytes: int,
    learning_backlog_candidate_rate: float,
    validation_holdout_fraction: float,
    retained_export_window_count: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_run_count, bool) or expected_run_count < 1:
        raise ValueError("expected_run_count must be >= 1")
    if isinstance(average_compact_row_bytes, bool) or average_compact_row_bytes < 1:
        raise ValueError("average_compact_row_bytes must be >= 1")
    if (
        isinstance(learning_backlog_candidate_rate, bool)
        or learning_backlog_candidate_rate <= 0
        or learning_backlog_candidate_rate > 1
    ):
        raise ValueError("learning_backlog_candidate_rate must be > 0 and <= 1")
    if (
        isinstance(validation_holdout_fraction, bool)
        or validation_holdout_fraction < 0
        or validation_holdout_fraction >= 1
    ):
        raise ValueError("validation_holdout_fraction must be >= 0 and < 1")
    if isinstance(retained_export_window_count, bool) or retained_export_window_count < 1:
        raise ValueError("retained_export_window_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    candidate_row_count = int(expected_run_count * learning_backlog_candidate_rate)
    validation_row_count = int(candidate_row_count * validation_holdout_fraction)
    training_row_count = candidate_row_count - validation_row_count
    export_row_count = candidate_row_count * retained_export_window_count
    export_bytes = export_row_count * average_compact_row_bytes
    rows_per_shard = (export_row_count + shard_count - 1) // shard_count
    bytes_per_shard = rows_per_shard * average_compact_row_bytes
    return {
        "profile": GENERATED_LEARNING_EXPORT_CAPACITY_PLAN_PROFILE,
        "source": "generated_script_runs.compact_learning_export_capacity_plan",
        "export_model": "compact_generated_run_learning_jsonl_snapshots",
        "expected_run_count": expected_run_count,
        "average_compact_row_bytes": average_compact_row_bytes,
        "learning_backlog_candidate_rate": learning_backlog_candidate_rate,
        "estimated_learning_candidate_row_count": candidate_row_count,
        "validation_holdout_fraction": validation_holdout_fraction,
        "estimated_training_row_count": training_row_count,
        "estimated_validation_row_count": validation_row_count,
        "retained_export_window_count": retained_export_window_count,
        "estimated_export_row_count": export_row_count,
        "estimated_export_bytes": export_bytes,
        "estimated_export_gibibytes": round(export_bytes / (1024**3), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_hash_plus_export_window",
            "estimated_rows_per_shard": rows_per_shard,
            "estimated_bytes_per_shard": bytes_per_shard,
            "estimated_mibibytes_per_shard": round(bytes_per_shard / (1024**2), 3),
        },
        "compact_row_shape": {
            "keys": ["script_id", "run_id", "export_window", "evidence_schema_version"],
            "features": [
                "acceptance_status",
                "learning_priority",
                "learning_signals",
                "recommended_focus",
                "quality_counters",
                "saved_information_rates",
                "runtime_failure_buckets",
                "selector_drift_buckets",
            ],
            "labels": ["human_review_label", "promotion_decision", "repair_outcome_bucket"],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
        },
        "export_boundaries": {
            "snapshot_format": "jsonl_or_parquet_compact_rows",
            "holdout_policy": "deterministic_script_id_run_id_bucket",
            "consumer": "manual_model_or_spec_improvement_review",
            "activation_gate": "manual_review_required",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_export_job",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_learning_snapshot_manifest_plan(
    *,
    expected_export_row_count: int,
    average_manifest_entry_bytes: int,
    export_window_count: int,
    shard_count: int,
    checkpoint_interval_windows: int,
) -> dict[str, object]:
    if isinstance(expected_export_row_count, bool) or expected_export_row_count < 1:
        raise ValueError("expected_export_row_count must be >= 1")
    if isinstance(average_manifest_entry_bytes, bool) or average_manifest_entry_bytes < 1:
        raise ValueError("average_manifest_entry_bytes must be >= 1")
    if isinstance(export_window_count, bool) or export_window_count < 1:
        raise ValueError("export_window_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(checkpoint_interval_windows, bool) or checkpoint_interval_windows < 1:
        raise ValueError("checkpoint_interval_windows must be >= 1")

    manifest_entry_count = export_window_count * shard_count
    manifest_bytes = manifest_entry_count * average_manifest_entry_bytes
    checkpoint_count = (export_window_count + checkpoint_interval_windows - 1) // checkpoint_interval_windows
    rows_per_export_window = (expected_export_row_count + export_window_count - 1) // export_window_count
    rows_per_shard_per_window = (rows_per_export_window + shard_count - 1) // shard_count
    return {
        "profile": GENERATED_LEARNING_SNAPSHOT_MANIFEST_PLAN_PROFILE,
        "source": "generated_script_runs.compact_learning_snapshot_manifest_plan",
        "manifest_model": "versioned_compact_learning_snapshot_manifest",
        "expected_export_row_count": expected_export_row_count,
        "average_manifest_entry_bytes": average_manifest_entry_bytes,
        "export_window_count": export_window_count,
        "shard_count": shard_count,
        "checkpoint_interval_windows": checkpoint_interval_windows,
        "estimated_manifest_entry_count": manifest_entry_count,
        "estimated_manifest_bytes": manifest_bytes,
        "estimated_manifest_mibibytes": round(manifest_bytes / (1024**2), 3),
        "estimated_checkpoint_count": checkpoint_count,
        "estimated_rows_per_export_window": rows_per_export_window,
        "estimated_rows_per_shard_per_window": rows_per_shard_per_window,
        "manifest_entry_shape": {
            "keys": ["snapshot_id", "export_window", "shard_id", "evidence_schema_version"],
            "lineage_fields": [
                "source_table",
                "source_run_watermark",
                "snapshot_created_at",
                "producer_version",
                "input_profile_digest",
            ],
            "statistics": [
                "row_count",
                "training_row_count",
                "validation_row_count",
                "byte_count",
                "learning_priority_counts",
                "learning_signal_counts",
            ],
            "integrity_fields": ["content_digest", "manifest_entry_digest"],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
        },
        "snapshot_boundaries": {
            "snapshot_format": "manifest_plus_compact_jsonl_or_parquet_parts",
            "versioning_policy": "monotonic_snapshot_id_with_export_window_watermark",
            "lineage_policy": "openlineage_style_dataset_facets_without_payloads",
            "change_policy": "delta_cdf_style_append_snapshot_manifest_only",
            "activation_gate": "manual_review_required",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_export_job",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_saved_field_coverage_plan(
    *,
    expected_run_count: int,
    average_declared_field_count: int,
    observed_field_coverage_rate: float,
    average_field_evidence_row_bytes: int,
    retained_evidence_window_count: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_run_count, bool) or expected_run_count < 1:
        raise ValueError("expected_run_count must be >= 1")
    if isinstance(average_declared_field_count, bool) or average_declared_field_count < 1:
        raise ValueError("average_declared_field_count must be >= 1")
    if (
        isinstance(observed_field_coverage_rate, bool)
        or observed_field_coverage_rate < 0
        or observed_field_coverage_rate > 1
    ):
        raise ValueError("observed_field_coverage_rate must be between 0 and 1")
    if isinstance(average_field_evidence_row_bytes, bool) or average_field_evidence_row_bytes < 1:
        raise ValueError("average_field_evidence_row_bytes must be >= 1")
    if isinstance(retained_evidence_window_count, bool) or retained_evidence_window_count < 1:
        raise ValueError("retained_evidence_window_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    declared_field_observation_count = expected_run_count * average_declared_field_count
    observed_field_evidence_count = int(declared_field_observation_count * observed_field_coverage_rate)
    missing_field_evidence_count = declared_field_observation_count - observed_field_evidence_count
    retained_field_evidence_row_count = observed_field_evidence_count * retained_evidence_window_count
    retained_field_evidence_bytes = retained_field_evidence_row_count * average_field_evidence_row_bytes
    rows_per_shard = (retained_field_evidence_row_count + shard_count - 1) // shard_count
    bytes_per_shard = rows_per_shard * average_field_evidence_row_bytes

    return {
        "profile": GENERATED_SAVED_FIELD_COVERAGE_PLAN_PROFILE,
        "source": "generated_script_runs.saved_field_coverage_plan",
        "coverage_model": "compact_saved_field_presence_and_quality_evidence",
        "expected_run_count": expected_run_count,
        "average_declared_field_count": average_declared_field_count,
        "observed_field_coverage_rate": observed_field_coverage_rate,
        "estimated_declared_field_observation_count": declared_field_observation_count,
        "estimated_observed_field_evidence_count": observed_field_evidence_count,
        "estimated_missing_field_evidence_count": missing_field_evidence_count,
        "retained_evidence_window_count": retained_evidence_window_count,
        "estimated_retained_field_evidence_row_count": retained_field_evidence_row_count,
        "average_field_evidence_row_bytes": average_field_evidence_row_bytes,
        "estimated_retained_field_evidence_bytes": retained_field_evidence_bytes,
        "estimated_retained_field_evidence_tebibytes": round(retained_field_evidence_bytes / (1024**4), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_hash_plus_field_name_hash_plus_evidence_window",
            "estimated_rows_per_shard": rows_per_shard,
            "estimated_bytes_per_shard": bytes_per_shard,
            "estimated_mibibytes_per_shard": round(bytes_per_shard / (1024**2), 3),
        },
        "field_evidence_row_shape": {
            "keys": ["script_id", "field_name_hash", "evidence_window", "schema_version"],
            "values": [
                "presence_count",
                "missing_count",
                "non_empty_count",
                "validation_failure_count",
                "template_noise_bucket",
                "saved_record_count_bucket",
            ],
            "raw_url_persisted": False,
            "raw_field_value_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "coverage_boundaries": {
            "evidence_source": "saved_information_summary_and_schema_validation_field_summary",
            "quality_gate": "manual_review_before_spec_or_script_promotion",
            "missing_field_policy": "aggregate_field_presence_gap_without_raw_values",
            "learning_sink": "compact_learning_export_snapshots",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_field_store",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_content_near_duplicate_index_plan(
    *,
    expected_saved_record_count: int,
    retained_signature_window_count: int,
    minhash_permutation_count: int,
    minhash_hash_bytes: int,
    average_signature_metadata_bytes: int,
    lsh_band_count: int,
    average_lsh_bucket_entry_bytes: int,
    candidate_pair_rate: float,
    average_candidate_pair_row_bytes: int,
    shard_count: int,
    target_lsh_entries_per_shard: int,
) -> dict[str, object]:
    if isinstance(expected_saved_record_count, bool) or expected_saved_record_count < 1:
        raise ValueError("expected_saved_record_count must be >= 1")
    if isinstance(retained_signature_window_count, bool) or retained_signature_window_count < 1:
        raise ValueError("retained_signature_window_count must be >= 1")
    if isinstance(minhash_permutation_count, bool) or minhash_permutation_count < 1:
        raise ValueError("minhash_permutation_count must be >= 1")
    if isinstance(minhash_hash_bytes, bool) or minhash_hash_bytes < 1:
        raise ValueError("minhash_hash_bytes must be >= 1")
    if isinstance(average_signature_metadata_bytes, bool) or average_signature_metadata_bytes < 0:
        raise ValueError("average_signature_metadata_bytes must be >= 0")
    if isinstance(lsh_band_count, bool) or lsh_band_count < 1:
        raise ValueError("lsh_band_count must be >= 1")
    if minhash_permutation_count % lsh_band_count != 0:
        raise ValueError("minhash_permutation_count must be divisible by lsh_band_count")
    if isinstance(average_lsh_bucket_entry_bytes, bool) or average_lsh_bucket_entry_bytes < 1:
        raise ValueError("average_lsh_bucket_entry_bytes must be >= 1")
    if isinstance(candidate_pair_rate, bool) or candidate_pair_rate < 0 or candidate_pair_rate > 1:
        raise ValueError("candidate_pair_rate must be between 0 and 1")
    if isinstance(average_candidate_pair_row_bytes, bool) or average_candidate_pair_row_bytes < 1:
        raise ValueError("average_candidate_pair_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(target_lsh_entries_per_shard, bool) or target_lsh_entries_per_shard < 1:
        raise ValueError("target_lsh_entries_per_shard must be >= 1")

    signature_row_bytes = minhash_permutation_count * minhash_hash_bytes + average_signature_metadata_bytes
    minhash_rows_per_band = minhash_permutation_count // lsh_band_count
    signature_row_count = expected_saved_record_count * retained_signature_window_count
    signature_bytes = signature_row_count * signature_row_bytes
    lsh_bucket_entry_count = signature_row_count * lsh_band_count
    lsh_bucket_bytes = lsh_bucket_entry_count * average_lsh_bucket_entry_bytes
    candidate_pair_count = int(expected_saved_record_count * candidate_pair_rate) * retained_signature_window_count
    candidate_pair_bytes = candidate_pair_count * average_candidate_pair_row_bytes
    total_bytes = signature_bytes + lsh_bucket_bytes + candidate_pair_bytes
    signatures_per_shard = (signature_row_count + shard_count - 1) // shard_count
    lsh_entries_per_shard = (lsh_bucket_entry_count + shard_count - 1) // shard_count
    candidate_pairs_per_shard = (candidate_pair_count + shard_count - 1) // shard_count
    bytes_per_shard = (total_bytes + shard_count - 1) // shard_count
    pressure_status = "bounded" if lsh_entries_per_shard <= target_lsh_entries_per_shard else "over_target"
    pressure_reason = (
        "estimated_lsh_entries_within_target"
        if pressure_status == "bounded"
        else "increase_shards_reduce_signature_windows_or_reduce_lsh_band_count"
    )

    return {
        "profile": GENERATED_CONTENT_NEAR_DUPLICATE_INDEX_PLAN_PROFILE,
        "source": "generated_script_runs.content_near_duplicate_index_plan",
        "dedupe_model": "compact_minhash_lsh_saved_content_signature_index",
        "external_references": [
            "datasketch_minhash_lsh",
            "text_dedup_minhash_lsh",
            "datatrove_large_scale_text_deduplication",
        ],
        "expected_saved_record_count": expected_saved_record_count,
        "retained_signature_window_count": retained_signature_window_count,
        "minhash_permutation_count": minhash_permutation_count,
        "minhash_hash_bytes": minhash_hash_bytes,
        "minhash_rows_per_band": minhash_rows_per_band,
        "average_signature_metadata_bytes": average_signature_metadata_bytes,
        "estimated_signature_row_count": signature_row_count,
        "estimated_signature_row_bytes": signature_row_bytes,
        "estimated_signature_bytes": signature_bytes,
        "lsh_band_count": lsh_band_count,
        "estimated_lsh_bucket_entry_count": lsh_bucket_entry_count,
        "average_lsh_bucket_entry_bytes": average_lsh_bucket_entry_bytes,
        "estimated_lsh_bucket_bytes": lsh_bucket_bytes,
        "candidate_pair_rate": candidate_pair_rate,
        "estimated_candidate_pair_count": candidate_pair_count,
        "average_candidate_pair_row_bytes": average_candidate_pair_row_bytes,
        "estimated_candidate_pair_bytes": candidate_pair_bytes,
        "estimated_total_bytes": total_bytes,
        "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
        "estimated_total_tebibytes": round(total_bytes / (1024**4), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "site_hash_plus_content_signature_window_plus_lsh_band",
            "estimated_signature_rows_per_shard": signatures_per_shard,
            "estimated_lsh_bucket_entries_per_shard": lsh_entries_per_shard,
            "estimated_candidate_pairs_per_shard": candidate_pairs_per_shard,
            "estimated_bytes_per_shard": bytes_per_shard,
            "estimated_gibibytes_per_shard": round(bytes_per_shard / (1024**3), 3),
            "target_lsh_entries_per_shard": target_lsh_entries_per_shard,
            "index_pressure": {"status": pressure_status, "reason": pressure_reason},
        },
        "signature_row_shape": {
            "keys": ["site_id", "content_signature_window", "record_identity_digest"],
            "values": [
                "minhash_signature_bytes",
                "useful_text_digest_prefix",
                "script_id",
                "generated_spec_version",
                "template_noise_bucket",
                "saved_field_coverage_bucket",
                "language_bucket",
                "content_length_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "lsh_bucket_entry_shape": {
            "keys": ["lsh_band_id", "band_hash_prefix", "content_signature_window", "site_hash"],
            "values": [
                "record_identity_digest",
                "signature_digest_prefix",
                "script_id",
                "quality_gate_status_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
        },
        "candidate_pair_row_shape": {
            "keys": ["content_signature_window", "site_hash", "candidate_pair_digest"],
            "values": [
                "left_record_identity_digest",
                "right_record_identity_digest",
                "estimated_jaccard_bucket",
                "shared_band_count_bucket",
                "review_action_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
        },
        "dedupe_boundaries": {
            "signature_source": "saved_information_summary_useful_text_digest_and_readability_signal",
            "index_strategy": "minhash_lsh_candidate_generation_before_manual_storage_policy_activation",
            "review_sink": "generated_learning_backlog_and_promotion_readiness_profile",
            "storage_skip_policy": "manual_strategy_descriptor_required_before_runtime_skip",
            "template_noise_policy": "near_duplicate_evidence_never_replaces_schema_validation_or_topic_relevance",
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_exact_content_hash",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_saved_information_yield_plan(
    *,
    expected_capture_count: int,
    baseline_extracted_bytes_per_capture: int,
    ai_extracted_bytes_per_capture: int,
    ai_script_coverage_rate: float,
    expected_script_count: int,
    per_script_template_signature_bytes: int,
    saved_record_index_row_bytes: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(baseline_extracted_bytes_per_capture, bool) or baseline_extracted_bytes_per_capture < 1:
        raise ValueError("baseline_extracted_bytes_per_capture must be >= 1")
    if isinstance(ai_extracted_bytes_per_capture, bool) or ai_extracted_bytes_per_capture < 1:
        raise ValueError("ai_extracted_bytes_per_capture must be >= 1")
    if ai_extracted_bytes_per_capture >= baseline_extracted_bytes_per_capture:
        raise ValueError(
            "ai_extracted_bytes_per_capture must be < baseline_extracted_bytes_per_capture; "
            "AI extraction is only useful when it saves bytes per capture"
        )
    if isinstance(ai_script_coverage_rate, bool) or not 0 <= ai_script_coverage_rate <= 1:
        raise ValueError("ai_script_coverage_rate must be >= 0 and <= 1")
    if isinstance(expected_script_count, bool) or expected_script_count < 1:
        raise ValueError("expected_script_count must be >= 1")
    if isinstance(per_script_template_signature_bytes, bool) or per_script_template_signature_bytes < 0:
        raise ValueError("per_script_template_signature_bytes must be >= 0")
    if isinstance(saved_record_index_row_bytes, bool) or saved_record_index_row_bytes < 1:
        raise ValueError("saved_record_index_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    ai_covered_capture_count = int(expected_capture_count * ai_script_coverage_rate)
    fallback_capture_count = expected_capture_count - ai_covered_capture_count

    baseline_total_bytes = expected_capture_count * baseline_extracted_bytes_per_capture
    ai_covered_total_bytes = ai_covered_capture_count * ai_extracted_bytes_per_capture
    fallback_total_bytes = fallback_capture_count * baseline_extracted_bytes_per_capture
    template_signature_total_bytes = expected_script_count * per_script_template_signature_bytes
    saved_record_index_total_bytes = expected_capture_count * saved_record_index_row_bytes

    ai_pipeline_total_bytes = (
        ai_covered_total_bytes
        + fallback_total_bytes
        + template_signature_total_bytes
        + saved_record_index_total_bytes
    )
    estimated_storage_bytes_saved = baseline_total_bytes - ai_pipeline_total_bytes
    estimated_savings_rate = round(estimated_storage_bytes_saved / baseline_total_bytes, 3)

    ai_captures_per_script = (
        math.ceil(ai_covered_capture_count / expected_script_count)
        if ai_covered_capture_count
        else 0
    )
    bytes_per_shard = math.ceil(ai_pipeline_total_bytes / shard_count)
    saved_record_index_bytes_per_shard = math.ceil(saved_record_index_total_bytes / shard_count)

    return {
        "profile": GENERATED_SAVED_INFORMATION_YIELD_PLAN_PROFILE,
        "source": "generated_script_runs.saved_information_yield_plan",
        "yield_model": (
            "ai_per_site_script_saves_typed_useful_fields_plus_template_signature_versus_full_readable_text_baseline"
        ),
        "external_references": [
            "extruct_embedded_metadata",
            "trafilatura_main_content_extraction",
            "diffbot_typed_field_confidence",
            "langextract_source_grounded_extraction",
        ],
        "expected_capture_count": expected_capture_count,
        "baseline": {
            "extracted_bytes_per_capture": baseline_extracted_bytes_per_capture,
            "expected_extracted_kind": "full_readable_text_plus_basic_metadata",
            "total_bytes": baseline_total_bytes,
            "total_pebibytes": round(baseline_total_bytes / (1024**5), 3),
        },
        "ai_extraction": {
            "extracted_bytes_per_capture": ai_extracted_bytes_per_capture,
            "expected_extracted_kind": "typed_useful_fields_plus_field_provenance_summary",
            "script_coverage_rate": ai_script_coverage_rate,
            "ai_covered_capture_count": ai_covered_capture_count,
            "fallback_capture_count": fallback_capture_count,
            "ai_covered_total_bytes": ai_covered_total_bytes,
            "fallback_total_bytes": fallback_total_bytes,
            "ai_covered_total_pebibytes": round(ai_covered_total_bytes / (1024**5), 3),
            "fallback_total_pebibytes": round(fallback_total_bytes / (1024**5), 3),
        },
        "template_signature": {
            "expected_script_count": expected_script_count,
            "per_script_template_signature_bytes": per_script_template_signature_bytes,
            "ai_captures_per_script": ai_captures_per_script,
            "total_bytes": template_signature_total_bytes,
            "total_gibibytes": round(template_signature_total_bytes / (1024**3), 3),
            "stored_once_per_script": True,
        },
        "saved_record_index": {
            "row_bytes": saved_record_index_row_bytes,
            "row_count": expected_capture_count,
            "total_bytes": saved_record_index_total_bytes,
            "total_tebibytes": round(saved_record_index_total_bytes / (1024**4), 3),
            "row_shape": [
                "capture_id",
                "script_id",
                "extraction_schema_version",
                "saved_record_digest_prefix",
                "useful_field_count",
                "tier_label",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
        },
        "ai_pipeline_total_bytes": ai_pipeline_total_bytes,
        "ai_pipeline_total_pebibytes": round(ai_pipeline_total_bytes / (1024**5), 3),
        "estimated_storage_bytes_saved": estimated_storage_bytes_saved,
        "estimated_storage_pebibytes_saved": round(estimated_storage_bytes_saved / (1024**5), 3),
        "estimated_savings_rate_vs_baseline": estimated_savings_rate,
        "saved_record_acceptance_contract": {
            "ai_extraction_does_not_remove_warc_raw_response_evidence": True,
            "ai_extraction_does_not_replace_readable_text_for_search_index": (
                "search_index_consumes_readable_text_or_saved_field_per_route_package_policy"
            ),
            "template_signature_used_to_detect_template_only_pages_and_skip_per_capture_template_save": True,
            "fallback_when_ai_script_rejected_or_low_confidence": "save_readable_text_baseline",
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_plus_capture_day_hash",
            "ai_pipeline_bytes_per_shard": bytes_per_shard,
            "ai_pipeline_gibibytes_per_shard": round(bytes_per_shard / (1024**3), 3),
            "saved_record_index_bytes_per_shard": saved_record_index_bytes_per_shard,
        },
        "complement_with": {
            "tier_readiness_plan": (
                "tier_b_evidence_kinds_include_structured_link_summary_and_readable_text_preview"
            ),
            "near_duplicate_index_plan": (
                "ai_extracted_field_signature_can_feed_minhash_lsh_near_duplicate_index"
            ),
            "payload_chunk_dedupe_capacity_plan": (
                "ai_extraction_savings_apply_to_derived_extracted_storage_not_to_raw_warc_payload"
            ),
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_extractor",
            "not_template_signature_trainer",
            "not_storage_skip_decision",
            "not_warc_writer",
            "not_search_index_writer",
            "not_replacement_for_warc_raw_response",
            "not_replacement_for_readable_text_extraction",
            "not_field_provenance_validator",
            "not_script_promotion_decision",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_extraction_schema_migration_plan(
    *,
    expected_script_count: int,
    average_schema_versions_per_script: int,
    saved_records_per_script_version: int,
    baseline_re_extraction_bytes_per_record: int,
    schema_lineage_row_bytes: int,
    migrated_records_rate: float,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_script_count, bool) or expected_script_count < 1:
        raise ValueError("expected_script_count must be >= 1")
    if isinstance(average_schema_versions_per_script, bool) or average_schema_versions_per_script < 1:
        raise ValueError("average_schema_versions_per_script must be >= 1")
    if isinstance(saved_records_per_script_version, bool) or saved_records_per_script_version < 1:
        raise ValueError("saved_records_per_script_version must be >= 1")
    if isinstance(baseline_re_extraction_bytes_per_record, bool) or baseline_re_extraction_bytes_per_record < 1:
        raise ValueError("baseline_re_extraction_bytes_per_record must be >= 1")
    if isinstance(schema_lineage_row_bytes, bool) or schema_lineage_row_bytes < 1:
        raise ValueError("schema_lineage_row_bytes must be >= 1")
    if isinstance(migrated_records_rate, bool) or not 0 <= migrated_records_rate <= 1:
        raise ValueError("migrated_records_rate must be >= 0 and <= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    total_schema_version_count = expected_script_count * average_schema_versions_per_script
    total_saved_records = total_schema_version_count * saved_records_per_script_version
    saved_records_under_latest_version = expected_script_count * saved_records_per_script_version
    saved_records_under_prior_versions = total_saved_records - saved_records_under_latest_version

    re_extracted_records_under_new_schema = int(
        saved_records_under_prior_versions * migrated_records_rate
    )
    awaiting_migration_records = saved_records_under_prior_versions - re_extracted_records_under_new_schema

    schema_lineage_row_count = total_schema_version_count
    schema_lineage_total_bytes = schema_lineage_row_count * schema_lineage_row_bytes
    migration_re_extraction_compute_bytes = (
        re_extracted_records_under_new_schema * baseline_re_extraction_bytes_per_record
    )

    schema_versions_per_shard = math.ceil(total_schema_version_count / shard_count)
    saved_records_per_shard = math.ceil(total_saved_records / shard_count)
    lineage_bytes_per_shard = math.ceil(schema_lineage_total_bytes / shard_count)

    return {
        "profile": GENERATED_EXTRACTION_SCHEMA_MIGRATION_PLAN_PROFILE,
        "source": "generated_script_runs.extraction_schema_migration_plan",
        "migration_model": (
            "version_tagged_saved_records_with_reviewer_approved_re_extraction_from_raw_warc"
        ),
        "external_references": [
            "airbyte_schema_change_handling",
            "singer_schema_record_versioning",
            "great_expectations_schema_expectations",
            "openlineage_dataset_version_lineage",
        ],
        "expected_script_count": expected_script_count,
        "average_schema_versions_per_script": average_schema_versions_per_script,
        "total_schema_version_count": total_schema_version_count,
        "saved_records": {
            "saved_records_per_script_version": saved_records_per_script_version,
            "total_saved_records": total_saved_records,
            "saved_records_under_latest_version": saved_records_under_latest_version,
            "saved_records_under_prior_versions": saved_records_under_prior_versions,
            "re_extracted_records_under_new_schema": re_extracted_records_under_new_schema,
            "awaiting_migration_records": awaiting_migration_records,
            "migrated_records_rate": migrated_records_rate,
        },
        "schema_lineage": {
            "row_count": schema_lineage_row_count,
            "row_bytes": schema_lineage_row_bytes,
            "total_bytes": schema_lineage_total_bytes,
            "total_gibibytes": round(schema_lineage_total_bytes / (1024**3), 3),
            "row_shape": [
                "script_id",
                "extraction_schema_version",
                "parent_extraction_schema_version",
                "migration_status",
                "reviewer_id",
                "approval_timestamp",
                "deprecated_at",
            ],
            "raw_url_persisted": False,
            "raw_field_value_persisted": False,
        },
        "migration_re_extraction": {
            "baseline_bytes_per_record": baseline_re_extraction_bytes_per_record,
            "compute_bytes": migration_re_extraction_compute_bytes,
            "compute_pebibytes": round(migration_re_extraction_compute_bytes / (1024**5), 3),
            "trigger": "reviewer_approved_promotion_of_new_extraction_schema_version",
            "source_evidence": "raw_warc_response_or_capture_artifact",
            "no_runtime_re_extraction_on_search_request": True,
        },
        "migration_contract": {
            "saved_records_under_prior_versions_preserved_for_audit": True,
            "search_index_version_tagged_per_saved_record": True,
            "rollback_to_prior_schema_version_supported": True,
            "rollback_keeps_re_extracted_records_under_their_own_version": True,
            "no_destructive_overwrite_of_prior_records": True,
            "reviewer_required_for_promotion_and_rollback": True,
        },
        "complement_with": {
            "saved_information_yield_plan": (
                "yield_plan_estimates_per_capture_extraction_cost_within_a_single_schema_version"
            ),
            "tier_readiness_plan": (
                "tier_a_structured_field_rows_carry_typed_extraction_schema_lineage"
            ),
            "near_duplicate_index_plan": (
                "near_duplicate_index_can_dedupe_re_extracted_records_only_within_the_same_schema_version"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_plus_extraction_schema_version_hash",
            "schema_versions_per_shard": schema_versions_per_shard,
            "saved_records_per_shard": saved_records_per_shard,
            "schema_lineage_bytes_per_shard": lineage_bytes_per_shard,
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_re_extractor",
            "not_runtime_warc_reader",
            "not_search_reindexer",
            "not_script_promotion_decision",
            "not_script_rollback_decision",
            "not_schema_lineage_writer",
            "not_replacement_for_capture_manifest",
            "not_replacement_for_warc_raw_response",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_schema_definitions_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_accuracy_improvement_tracking_plan(
    *,
    expected_script_count: int,
    expected_versions_per_year: int,
    project_horizon_years: int,
    benchmark_sample_size_per_version: int,
    accuracy_metric_count: int,
    accuracy_history_row_bytes: int,
    regression_alert_row_bytes: int,
    benchmark_fixture_bytes_per_url: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_script_count, bool) or expected_script_count < 1:
        raise ValueError("expected_script_count must be >= 1")
    if isinstance(expected_versions_per_year, bool) or expected_versions_per_year < 1:
        raise ValueError("expected_versions_per_year must be >= 1")
    if isinstance(project_horizon_years, bool) or project_horizon_years < 1:
        raise ValueError("project_horizon_years must be >= 1")
    if isinstance(benchmark_sample_size_per_version, bool) or benchmark_sample_size_per_version < 1:
        raise ValueError("benchmark_sample_size_per_version must be >= 1")
    if isinstance(accuracy_metric_count, bool) or accuracy_metric_count < 1:
        raise ValueError("accuracy_metric_count must be >= 1")
    if isinstance(accuracy_history_row_bytes, bool) or accuracy_history_row_bytes < 1:
        raise ValueError("accuracy_history_row_bytes must be >= 1")
    if isinstance(regression_alert_row_bytes, bool) or regression_alert_row_bytes < 1:
        raise ValueError("regression_alert_row_bytes must be >= 1")
    if isinstance(benchmark_fixture_bytes_per_url, bool) or benchmark_fixture_bytes_per_url < 1:
        raise ValueError("benchmark_fixture_bytes_per_url must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    total_versions = expected_script_count * expected_versions_per_year * project_horizon_years
    accuracy_history_row_count = total_versions * accuracy_metric_count
    accuracy_history_total_bytes = accuracy_history_row_count * accuracy_history_row_bytes

    # assume ~5% of version promotions trigger a regression alert that operator must
    # review before promotion is finalized
    regression_alert_count = int(total_versions * 0.05)
    regression_alert_total_bytes = regression_alert_count * regression_alert_row_bytes

    benchmark_fixture_url_count = total_versions * benchmark_sample_size_per_version
    benchmark_fixture_total_bytes = benchmark_fixture_url_count * benchmark_fixture_bytes_per_url

    accuracy_history_bytes_per_shard = math.ceil(accuracy_history_total_bytes / shard_count)
    benchmark_fixture_bytes_per_shard = math.ceil(benchmark_fixture_total_bytes / shard_count)

    return {
        "profile": GENERATED_ACCURACY_IMPROVEMENT_TRACKING_PLAN_PROFILE,
        "source": "generated_script_runs.accuracy_improvement_tracking_plan",
        "tracking_model": (
            "per_script_version_benchmark_accuracy_metric_history_with_monotone_promotion_gate"
        ),
        "external_references": [
            "webarena_task_level_benchmark",
            "great_expectations_validation_outcome",
            "evidently_drift_monitoring",
            "openlineage_run_dataset_versioning",
        ],
        "expected_script_count": expected_script_count,
        "expected_versions_per_year": expected_versions_per_year,
        "project_horizon_years": project_horizon_years,
        "total_versions": total_versions,
        "accuracy_metric_count": accuracy_metric_count,
        "accuracy_metric_kinds": [
            "field_fill_rate",
            "schema_validation_pass_rate",
            "provenance_coverage_rate",
            "confidence_above_threshold_rate",
            "false_positive_estimate_rate",
        ],
        "accuracy_history": {
            "row_count": accuracy_history_row_count,
            "row_bytes": accuracy_history_row_bytes,
            "total_bytes": accuracy_history_total_bytes,
            "total_gibibytes": round(accuracy_history_total_bytes / (1024**3), 3),
            "row_shape": [
                "script_id",
                "extraction_schema_version",
                "benchmark_fixture_version",
                "metric_kind",
                "metric_value_bucket",
                "sample_size",
                "recorded_at_day",
            ],
            "raw_url_persisted": False,
            "raw_field_value_persisted": False,
        },
        "regression_alerts": {
            "expected_alert_rate_of_total_versions": 0.05,
            "row_count": regression_alert_count,
            "row_bytes": regression_alert_row_bytes,
            "total_bytes": regression_alert_total_bytes,
            "total_mibibytes": round(regression_alert_total_bytes / (1024**2), 3),
            "row_shape": [
                "script_id",
                "from_extraction_schema_version",
                "to_extraction_schema_version",
                "regressed_metric_kind",
                "regression_delta_bucket",
                "reviewer_id",
                "alert_status",
                "alert_day",
            ],
            "alert_status_terminal_states": [
                "reviewer_approved_promotion_anyway",
                "reviewer_blocked_promotion",
                "auto_blocked_promotion_pending_review",
            ],
        },
        "benchmark_fixtures": {
            "sample_size_per_version": benchmark_sample_size_per_version,
            "fixture_url_count": benchmark_fixture_url_count,
            "bytes_per_url": benchmark_fixture_bytes_per_url,
            "total_bytes": benchmark_fixture_total_bytes,
            "total_gibibytes": round(benchmark_fixture_total_bytes / (1024**3), 3),
            "fixture_kind": "frozen_capture_id_set_with_expected_field_payload_digest",
            "rotation_policy": "append_only_per_version_no_destructive_rewrite",
            "raw_url_persisted": False,
        },
        "accuracy_improvement_contract": {
            "monotone_promotion_gate": (
                "promote_v_n_plus_1_only_if_no_required_metric_regresses_more_than_tolerance"
            ),
            "tolerance_bucket": "metric_value_bucket_at_or_within_one_bucket_of_prior_best",
            "reviewer_can_override_monotone_gate_with_recorded_reason": True,
            "rollback_to_prior_version_keeps_its_own_accuracy_history": True,
            "no_destructive_overwrite_of_accuracy_history": True,
            "benchmark_fixture_is_version_pinned": True,
            "false_positive_estimate_uses_reviewer_label_or_provenance_failure": True,
        },
        "complement_with": {
            "extraction_schema_migration_plan": (
                "schema_migration_plan_governs_storage_of_records_under_old_schema; "
                "accuracy_tracking_plan_governs_promotion_decision_between_versions"
            ),
            "saved_information_yield_plan": (
                "accuracy_improvement_drives_higher_typed_field_yield_per_capture"
            ),
            "usefulness_pressure_profile": (
                "usefulness_pressure_profile_reports_runtime_signals_per_run; "
                "accuracy_tracking_plan_aggregates_per_version_history_over_project_horizon"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_plus_extraction_schema_version_hash",
            "accuracy_history_bytes_per_shard": accuracy_history_bytes_per_shard,
            "benchmark_fixture_bytes_per_shard": benchmark_fixture_bytes_per_shard,
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_benchmark_executor",
            "not_runtime_metric_writer",
            "not_runtime_alert_writer",
            "not_runtime_promotion_gate",
            "not_runtime_rollback_decision",
            "not_replacement_for_evaluation_repair_loop",
            "not_replacement_for_usefulness_pressure_profile",
            "not_reviewer_workflow_executor",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_metric_thresholds_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_provenance_audit_ledger_plan(
    *,
    expected_script_count: int,
    expected_runs_per_script_per_year: int,
    project_horizon_years: int,
    provenance_row_bytes: int,
    prompt_artifact_row_bytes: int,
    model_version_registry_row_bytes: int,
    expected_distinct_prompt_artifacts_per_script: int,
    expected_distinct_model_versions: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_script_count, bool) or expected_script_count < 1:
        raise ValueError("expected_script_count must be >= 1")
    if isinstance(expected_runs_per_script_per_year, bool) or expected_runs_per_script_per_year < 1:
        raise ValueError("expected_runs_per_script_per_year must be >= 1")
    if isinstance(project_horizon_years, bool) or project_horizon_years < 1:
        raise ValueError("project_horizon_years must be >= 1")
    if isinstance(provenance_row_bytes, bool) or provenance_row_bytes < 1:
        raise ValueError("provenance_row_bytes must be >= 1")
    if isinstance(prompt_artifact_row_bytes, bool) or prompt_artifact_row_bytes < 1:
        raise ValueError("prompt_artifact_row_bytes must be >= 1")
    if isinstance(model_version_registry_row_bytes, bool) or model_version_registry_row_bytes < 1:
        raise ValueError("model_version_registry_row_bytes must be >= 1")
    if (
        isinstance(expected_distinct_prompt_artifacts_per_script, bool)
        or expected_distinct_prompt_artifacts_per_script < 1
    ):
        raise ValueError("expected_distinct_prompt_artifacts_per_script must be >= 1")
    if isinstance(expected_distinct_model_versions, bool) or expected_distinct_model_versions < 1:
        raise ValueError("expected_distinct_model_versions must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    total_runs = expected_script_count * expected_runs_per_script_per_year * project_horizon_years
    provenance_total_bytes = total_runs * provenance_row_bytes

    prompt_artifact_row_count = expected_script_count * expected_distinct_prompt_artifacts_per_script
    prompt_artifact_total_bytes = prompt_artifact_row_count * prompt_artifact_row_bytes

    model_version_total_bytes = expected_distinct_model_versions * model_version_registry_row_bytes

    total_bytes = (
        provenance_total_bytes + prompt_artifact_total_bytes + model_version_total_bytes
    )

    provenance_bytes_per_shard = math.ceil(provenance_total_bytes / shard_count)
    prompt_artifact_bytes_per_shard = math.ceil(prompt_artifact_total_bytes / shard_count)

    return {
        "profile": GENERATED_PROVENANCE_AUDIT_LEDGER_PLAN_PROFILE,
        "source": "generated_script_runs.provenance_audit_ledger_plan",
        "ledger_model": (
            "append_only_provenance_run_ledger_plus_prompt_artifact_index_plus_model_version_registry"
        ),
        "external_references": [
            "openlineage_run_dataset_lineage",
            "archivematica_premis_event_agent_metadata",
            "guardrails_ai_validation_evidence",
            "mlflow_model_registry_versioned_models",
        ],
        "expected_script_count": expected_script_count,
        "expected_runs_per_script_per_year": expected_runs_per_script_per_year,
        "project_horizon_years": project_horizon_years,
        "total_runs": total_runs,
        "provenance_ledger": {
            "row_count": total_runs,
            "row_bytes": provenance_row_bytes,
            "total_bytes": provenance_total_bytes,
            "total_gibibytes": round(provenance_total_bytes / (1024**3), 3),
            "row_shape": [
                "run_id",
                "script_id",
                "extraction_schema_version",
                "prompt_artifact_digest_prefix",
                "model_version_id",
                "code_artifact_digest_prefix",
                "reviewer_id",
                "approval_status",
                "approval_timestamp_day",
                "policy_version",
            ],
            "append_only": True,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
            "raw_script_source_persisted": False,
            "raw_url_persisted": False,
        },
        "prompt_artifact_index": {
            "row_count": prompt_artifact_row_count,
            "row_bytes": prompt_artifact_row_bytes,
            "total_bytes": prompt_artifact_total_bytes,
            "total_mibibytes": round(prompt_artifact_total_bytes / (1024**2), 3),
            "row_shape": [
                "prompt_artifact_digest",
                "script_id",
                "prompt_template_version",
                "prompt_input_sample_count",
                "first_seen_day",
                "last_seen_day",
            ],
            "artifact_storage_strategy": (
                "off_database_object_keyed_by_digest_referenced_from_provenance_ledger"
            ),
        },
        "model_version_registry": {
            "row_count": expected_distinct_model_versions,
            "row_bytes": model_version_registry_row_bytes,
            "total_bytes": model_version_total_bytes,
            "total_mibibytes": round(model_version_total_bytes / (1024**2), 3),
            "row_shape": [
                "model_version_id",
                "model_provider",
                "model_family",
                "model_release_date",
                "deprecated_at",
                "configuration_digest",
            ],
            "registry_kind": "append_only_versioned_no_destructive_removal",
        },
        "audit_ledger_contract": {
            "append_only_no_destructive_overwrite": True,
            "every_run_writes_a_row_before_emitting_any_saved_record": True,
            "approval_status_terminal_states": [
                "draft",
                "trial_accepted",
                "trial_rejected",
                "promoted",
                "demoted",
                "rolled_back",
            ],
            "saved_records_link_to_provenance_via_run_id_and_extraction_schema_version": True,
            "reviewer_approval_signs_the_provenance_row_at_promotion_time": True,
            "model_version_registry_is_required_before_any_run_references_a_version": True,
            "deletion_of_provenance_row_is_NOT_supported_without_legal_workflow": True,
        },
        "complement_with": {
            "extraction_schema_migration_plan": (
                "provenance_run_links_a_saved_record_to_the_extraction_schema_version_that_produced_it"
            ),
            "accuracy_improvement_tracking_plan": (
                "accuracy_history_rows_reference_provenance_run_id_for_per_version_audit"
            ),
            "saved_information_yield_plan": (
                "saved_record_index_row_carries_provenance_run_id_back_to_audit_ledger"
            ),
            "usefulness_pressure_profile": (
                "runtime_pressure_signals_can_be_joined_with_provenance_audit_history_offline"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_plus_run_day_hash",
            "provenance_bytes_per_shard": provenance_bytes_per_shard,
            "prompt_artifact_bytes_per_shard": prompt_artifact_bytes_per_shard,
        },
        "estimated_total_bytes": total_bytes,
        "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_ledger_writer",
            "not_runtime_prompt_artifact_writer",
            "not_runtime_model_version_registry_writer",
            "not_reviewer_workflow_executor",
            "not_legal_deletion_workflow",
            "not_replacement_for_extraction_schema_migration_plan",
            "not_replacement_for_accuracy_improvement_tracking_plan",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_script_source_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_user_topic_intent_ledger_plan(
    *,
    expected_user_topic_intent_count: int,
    expected_pivot_sites_per_intent: int,
    average_intent_row_bytes: int,
    average_topic_profile_row_bytes: int,
    average_intent_state_transition_row_bytes: int,
    expected_intent_state_transitions_per_intent: int,
    expected_active_intent_ratio: float,
    project_horizon_years: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_user_topic_intent_count, bool) or expected_user_topic_intent_count < 1:
        raise ValueError("expected_user_topic_intent_count must be >= 1")
    if isinstance(expected_pivot_sites_per_intent, bool) or expected_pivot_sites_per_intent < 1:
        raise ValueError("expected_pivot_sites_per_intent must be >= 1")
    if isinstance(average_intent_row_bytes, bool) or average_intent_row_bytes < 1:
        raise ValueError("average_intent_row_bytes must be >= 1")
    if isinstance(average_topic_profile_row_bytes, bool) or average_topic_profile_row_bytes < 1:
        raise ValueError("average_topic_profile_row_bytes must be >= 1")
    if (
        isinstance(average_intent_state_transition_row_bytes, bool)
        or average_intent_state_transition_row_bytes < 1
    ):
        raise ValueError("average_intent_state_transition_row_bytes must be >= 1")
    if (
        isinstance(expected_intent_state_transitions_per_intent, bool)
        or expected_intent_state_transitions_per_intent < 1
    ):
        raise ValueError("expected_intent_state_transitions_per_intent must be >= 1")
    if isinstance(expected_active_intent_ratio, bool) or not 0 <= expected_active_intent_ratio <= 1:
        raise ValueError("expected_active_intent_ratio must be >= 0 and <= 1")
    if isinstance(project_horizon_years, bool) or project_horizon_years < 1:
        raise ValueError("project_horizon_years must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    intent_total_bytes = expected_user_topic_intent_count * average_intent_row_bytes
    topic_profile_row_count = expected_user_topic_intent_count
    topic_profile_total_bytes = topic_profile_row_count * average_topic_profile_row_bytes
    state_transition_row_count = (
        expected_user_topic_intent_count * expected_intent_state_transitions_per_intent
    )
    state_transition_total_bytes = (
        state_transition_row_count * average_intent_state_transition_row_bytes
    )
    pivot_site_count = expected_user_topic_intent_count * expected_pivot_sites_per_intent
    active_intent_count = int(expected_user_topic_intent_count * expected_active_intent_ratio)

    total_bytes = intent_total_bytes + topic_profile_total_bytes + state_transition_total_bytes

    intent_bytes_per_shard = math.ceil(intent_total_bytes / shard_count)
    state_transition_bytes_per_shard = math.ceil(state_transition_total_bytes / shard_count)

    return {
        "profile": GENERATED_USER_TOPIC_INTENT_LEDGER_PLAN_PROFILE,
        "source": "generated_script_runs.user_topic_intent_ledger_plan",
        "ledger_model": (
            "append_only_user_topic_intent_ledger_linking_topic_profile_to_generated_script_to_recurring_schedule_to_provenance_audit_to_accuracy_history"
        ),
        "external_references": [
            "hyphe_human_in_the_loop_corpus_construction",
            "label_studio_review_task_export",
            "openlineage_run_dataset_lineage",
            "archivematica_premis_event_agent_metadata",
        ],
        "expected_user_topic_intent_count": expected_user_topic_intent_count,
        "expected_pivot_sites_per_intent": expected_pivot_sites_per_intent,
        "project_horizon_years": project_horizon_years,
        "user_topic_intent_ledger": {
            "row_count": expected_user_topic_intent_count,
            "row_bytes": average_intent_row_bytes,
            "total_bytes": intent_total_bytes,
            "total_mibibytes": round(intent_total_bytes / (1024**2), 3),
            "row_shape": [
                "intent_id",
                "user_id",
                "topic_label_bucket",
                "topic_profile_id",
                "pivot_site_id_set_digest",
                "current_state",
                "first_submitted_day",
                "last_state_transition_day",
                "active_recurring_schedule_id",
                "generated_script_id_set_digest",
                "policy_version",
            ],
            "append_only": True,
            "raw_user_id_persisted": False,
            "raw_topic_label_persisted": False,
            "raw_pivot_site_url_persisted": False,
        },
        "topic_profile_index": {
            "row_count": topic_profile_row_count,
            "row_bytes": average_topic_profile_row_bytes,
            "total_bytes": topic_profile_total_bytes,
            "total_mibibytes": round(topic_profile_total_bytes / (1024**2), 3),
            "row_shape": [
                "topic_profile_id",
                "topic_label_bucket",
                "positive_term_count_bucket",
                "negative_term_count_bucket",
                "uncertainty_threshold_bucket",
                "scorer_version_id",
                "last_review_day",
            ],
            "raw_term_strings_persisted": False,
        },
        "intent_state_transition_log": {
            "row_count": state_transition_row_count,
            "row_bytes": average_intent_state_transition_row_bytes,
            "total_bytes": state_transition_total_bytes,
            "total_mibibytes": round(state_transition_total_bytes / (1024**2), 3),
            "row_shape": [
                "intent_id",
                "from_state",
                "to_state",
                "reviewer_id",
                "transition_timestamp_day",
                "transition_reason_bucket",
                "policy_version",
            ],
            "intent_state_terminal_states": [
                "draft",
                "approved",
                "generating",
                "running",
                "paused",
                "retired",
            ],
        },
        "pivot_site_summary": {
            "total_pivot_site_count": pivot_site_count,
            "active_intent_count": active_intent_count,
            "active_intent_ratio": expected_active_intent_ratio,
        },
        "user_topic_intent_contract": {
            "append_only_no_destructive_overwrite": True,
            "intent_links_to_topic_profile_id_required_before_generating_state": True,
            "intent_transition_to_running_requires_reviewer_approval": True,
            "intent_retire_pauses_recurring_schedule_but_preserves_provenance_and_accuracy_history": True,
            "user_id_and_topic_label_persisted_as_bucket_or_digest_only_not_raw_for_review_privacy": True,
            "pivot_site_id_set_persisted_as_digest_for_audit_not_raw_url_list": True,
            "operator_can_clone_intent_to_a_new_intent_id_for_topic_drift_without_destructive_overwrite": True,
            "no_runtime_intent_state_transition_taken_by_this_plan": True,
        },
        "complement_with": {
            "provenance_audit_ledger_plan": (
                "every_intent_transition_to_running_must_reference_one_or_more_provenance_run_ids"
            ),
            "accuracy_improvement_tracking_plan": (
                "intent_running_state_must_have_at_least_one_active_accuracy_history_row"
            ),
            "extraction_schema_migration_plan": (
                "intent_topic_drift_may_trigger_extraction_schema_version_promotion"
            ),
            "topic_velocity_recrawl_plan": (
                "intent_topic_velocity_band_is_one_input_to_pivot_site_recrawl_interval"
            ),
            "recurring_schedule_capacity_plan": (
                "intent_running_state_owns_an_active_recurring_schedule_id"
            ),
            "saved_information_yield_plan": (
                "intent_owns_saved_records_via_generated_script_id_set"
            ),
            "frontier_exploration_bandit_plan": (
                "logged_bandit_context_can_include_intent_id_for_per_intent_off_policy_evaluation"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "user_id_hash_prefix",
            "intent_bytes_per_shard": intent_bytes_per_shard,
            "state_transition_bytes_per_shard": state_transition_bytes_per_shard,
        },
        "estimated_total_bytes": total_bytes,
        "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_intent_ledger_writer",
            "not_runtime_topic_profile_writer",
            "not_runtime_intent_state_transition_executor",
            "not_runtime_generated_script_creator",
            "not_runtime_recurring_schedule_creator",
            "not_reviewer_workflow_executor",
            "not_topic_drift_detector",
            "not_replacement_for_topic_review",
            "not_replacement_for_provenance_audit_ledger_plan",
            "not_replacement_for_accuracy_improvement_tracking_plan",
            "raw_user_id_not_returned",
            "raw_topic_label_not_returned",
            "raw_pivot_site_urls_not_returned",
            "raw_term_strings_not_returned",
            "raw_field_values_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_spec_compilation_readiness_plan(
    *,
    expected_script_count: int,
    expected_active_spec_versions_per_script: int,
    average_site_profile_row_bytes: int,
    average_route_spec_row_bytes: int,
    average_extraction_spec_row_bytes: int,
    average_action_plan_row_bytes: int,
    average_capability_grant_row_bytes: int,
    average_compiled_adapter_cache_bytes_per_version: int,
    expected_capabilities_per_spec: int,
    expected_action_steps_per_spec: int,
    expected_route_patterns_per_spec: int,
    fallback_python_script_count_per_horizon: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_script_count, bool) or expected_script_count < 1:
        raise ValueError("expected_script_count must be >= 1")
    if (
        isinstance(expected_active_spec_versions_per_script, bool)
        or expected_active_spec_versions_per_script < 1
    ):
        raise ValueError("expected_active_spec_versions_per_script must be >= 1")
    for name, value in (
        ("average_site_profile_row_bytes", average_site_profile_row_bytes),
        ("average_route_spec_row_bytes", average_route_spec_row_bytes),
        ("average_extraction_spec_row_bytes", average_extraction_spec_row_bytes),
        ("average_action_plan_row_bytes", average_action_plan_row_bytes),
        ("average_capability_grant_row_bytes", average_capability_grant_row_bytes),
        ("average_compiled_adapter_cache_bytes_per_version", average_compiled_adapter_cache_bytes_per_version),
        ("expected_capabilities_per_spec", expected_capabilities_per_spec),
        ("expected_action_steps_per_spec", expected_action_steps_per_spec),
        ("expected_route_patterns_per_spec", expected_route_patterns_per_spec),
    ):
        if isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} must be >= 1")
    if isinstance(fallback_python_script_count_per_horizon, bool) or fallback_python_script_count_per_horizon < 0:
        raise ValueError("fallback_python_script_count_per_horizon must be >= 0")
    if fallback_python_script_count_per_horizon > expected_script_count:
        raise ValueError(
            "fallback_python_script_count_per_horizon must be <= expected_script_count"
        )
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    total_active_specs = expected_script_count * expected_active_spec_versions_per_script

    site_profile_total_bytes = expected_script_count * average_site_profile_row_bytes
    route_spec_total_bytes = (
        total_active_specs * expected_route_patterns_per_spec * average_route_spec_row_bytes
    )
    extraction_spec_total_bytes = total_active_specs * average_extraction_spec_row_bytes
    action_plan_total_bytes = (
        total_active_specs * expected_action_steps_per_spec * average_action_plan_row_bytes
    )
    capability_grant_total_bytes = (
        total_active_specs * expected_capabilities_per_spec * average_capability_grant_row_bytes
    )
    adapter_cache_total_bytes = (
        total_active_specs * average_compiled_adapter_cache_bytes_per_version
    )

    total_bytes = (
        site_profile_total_bytes
        + route_spec_total_bytes
        + extraction_spec_total_bytes
        + action_plan_total_bytes
        + capability_grant_total_bytes
        + adapter_cache_total_bytes
    )

    fallback_python_rate = round(fallback_python_script_count_per_horizon / expected_script_count, 6)

    site_profile_bytes_per_shard = math.ceil(site_profile_total_bytes / shard_count)
    adapter_cache_bytes_per_shard = math.ceil(adapter_cache_total_bytes / shard_count)

    return {
        "profile": GENERATED_SPEC_COMPILATION_READINESS_PLAN_PROFILE,
        "source": "generated_script_runs.spec_compilation_readiness_plan",
        "compilation_model": (
            "ai_emits_declarative_spec_quartet_site_profile_route_spec_extraction_spec_action_plan_compiled_by_controlled_runtime_with_python_fallback_for_unsupported_edges"
        ),
        "external_references": [
            "airbyte_declarative_source_yaml_manifest",
            "stagehand_browser_action_ir",
            "firecrawl_extract_schema_only_api",
            "outlines_constrained_structured_generation",
            "guardrails_ai_validator_composition",
            "robot_framework_browser_action_dsl",
        ],
        "expected_script_count": expected_script_count,
        "expected_active_spec_versions_per_script": expected_active_spec_versions_per_script,
        "total_active_specs": total_active_specs,
        "spec_quartet": {
            "site_profile": {
                "purpose": "site_type_plus_common_page_types_plus_pagination_login_signals",
                "row_count": expected_script_count,
                "row_bytes": average_site_profile_row_bytes,
                "total_bytes": site_profile_total_bytes,
                "row_shape": [
                    "script_id",
                    "site_kind_bucket",
                    "list_page_pattern_count",
                    "detail_page_pattern_count",
                    "auth_required",
                    "pagination_kind_bucket",
                    "first_observed_day",
                    "policy_version",
                ],
            },
            "route_spec": {
                "purpose": "url_pattern_to_processor_kind_mapping",
                "row_count": total_active_specs * expected_route_patterns_per_spec,
                "row_bytes": average_route_spec_row_bytes,
                "total_bytes": route_spec_total_bytes,
                "row_shape": [
                    "script_id",
                    "spec_version",
                    "route_pattern_digest_prefix",
                    "processor_kind_bucket",
                    "expected_extraction_schema_version",
                ],
                "raw_url_pattern_persisted": False,
            },
            "extraction_spec": {
                "purpose": "typed_field_set_plus_required_set_plus_quality_expectations",
                "row_count": total_active_specs,
                "row_bytes": average_extraction_spec_row_bytes,
                "total_bytes": extraction_spec_total_bytes,
                "row_shape": [
                    "script_id",
                    "spec_version",
                    "field_count_bucket",
                    "required_field_count_bucket",
                    "quality_expectation_set_digest",
                    "linked_extraction_schema_version",
                ],
                "raw_field_definitions_persisted": False,
            },
            "action_plan": {
                "purpose": "controlled_action_ir_navigate_click_wait_paginate_extract_collect_links_emit_capture_emit_discovered_url",
                "row_count": total_active_specs * expected_action_steps_per_spec,
                "row_bytes": average_action_plan_row_bytes,
                "total_bytes": action_plan_total_bytes,
                "row_shape": [
                    "script_id",
                    "spec_version",
                    "step_index",
                    "action_kind_bucket",
                    "selector_digest_prefix",
                    "capability_id",
                    "retry_policy_bucket",
                ],
                "raw_selector_persisted": False,
            },
        },
        "capability_grants": {
            "purpose": "explicit_runtime_capability_grants_required_by_action_plan_steps",
            "row_count": total_active_specs * expected_capabilities_per_spec,
            "row_bytes": average_capability_grant_row_bytes,
            "total_bytes": capability_grant_total_bytes,
            "capability_kind_set": [
                "requests_fetch",
                "browser_navigate",
                "browser_click",
                "browser_wait",
                "browser_scroll",
                "extract_text",
                "extract_structured",
                "collect_links",
                "emit_capture",
                "emit_discovered_url",
            ],
        },
        "compiled_adapter_cache": {
            "purpose": "spec_quartet_compiled_into_executable_adapter_per_version_cached_in_object_storage",
            "row_count": total_active_specs,
            "bytes_per_version": average_compiled_adapter_cache_bytes_per_version,
            "total_bytes": adapter_cache_total_bytes,
            "total_gibibytes": round(adapter_cache_total_bytes / (1024**3), 3),
            "cache_storage_strategy": "object_keyed_by_spec_version_digest_referenced_from_provenance_audit_ledger",
        },
        "python_fallback": {
            "count_per_horizon": fallback_python_script_count_per_horizon,
            "rate_of_total_scripts": fallback_python_rate,
            "fallback_kind": "hand_written_python_for_sites_uncovered_by_spec_quartet_must_pass_route_package_governance",
            "promotion_gate": "manual_reviewer_approval_via_route_package_acceptance",
        },
        "spec_compilation_contract": {
            "ai_default_output_is_spec_quartet_not_python_source": True,
            "controlled_runtime_compiles_spec_quartet_into_executable_adapter": True,
            "every_action_plan_step_requires_an_explicit_capability_grant": True,
            "spec_quartet_versioned_alongside_extraction_schema_version": True,
            "python_fallback_only_for_edges_unsupported_by_spec_quartet_and_requires_route_package_governance": True,
            "reviewer_promotion_required_before_compiled_adapter_runs_in_production": True,
            "no_runtime_eval_of_ai_generated_python_without_reviewer_approval": True,
        },
        "complement_with": {
            "extraction_schema_migration_plan": (
                "spec_quartet_version_drives_extraction_schema_version_migration"
            ),
            "provenance_audit_ledger_plan": (
                "compiled_adapter_cache_object_referenced_from_provenance_run_row"
            ),
            "saved_information_yield_plan": (
                "spec_quartet_compilation_does_not_change_per_capture_yield_estimate"
            ),
            "user_topic_intent_ledger_plan": (
                "intent_generating_state_must_produce_a_spec_quartet_set_not_python_source"
            ),
            "frontier_exploration_bandit_plan": (
                "spec_quartet_compilation_is_orthogonal_to_strategy_descriptor_arm_selection"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "script_id_plus_spec_version_hash",
            "site_profile_bytes_per_shard": site_profile_bytes_per_shard,
            "adapter_cache_bytes_per_shard": adapter_cache_bytes_per_shard,
        },
        "estimated_total_bytes": total_bytes,
        "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_spec_compiler",
            "not_runtime_adapter_executor",
            "not_runtime_capability_grant_writer",
            "not_runtime_python_fallback_runner",
            "not_reviewer_workflow_executor",
            "not_replacement_for_route_package_governance",
            "not_replacement_for_extraction_schema_migration_plan",
            "raw_selector_not_returned",
            "raw_field_definitions_not_returned",
            "raw_url_pattern_not_returned",
            "raw_python_source_not_returned",
            "raw_compiled_adapter_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _generated_recurring_schedule_capacity_plan(
    *,
    expected_site_count: int,
    topics_per_site: int,
    average_interval_hours: int,
    average_urls_per_run: int,
    average_schedule_row_bytes: int,
    worker_count: int,
    shard_count: int,
    concurrency_policy: str,
    starting_deadline_seconds: int,
    successful_history_limit: int,
    failed_history_limit: int,
    time_zone: str,
) -> dict[str, object]:
    if isinstance(expected_site_count, bool) or expected_site_count < 1:
        raise ValueError("expected_site_count must be >= 1")
    if isinstance(topics_per_site, bool) or topics_per_site < 1:
        raise ValueError("topics_per_site must be >= 1")
    if isinstance(average_interval_hours, bool) or average_interval_hours < 1:
        raise ValueError("average_interval_hours must be >= 1")
    if isinstance(average_urls_per_run, bool) or average_urls_per_run < 1:
        raise ValueError("average_urls_per_run must be >= 1")
    if isinstance(average_schedule_row_bytes, bool) or average_schedule_row_bytes < 1:
        raise ValueError("average_schedule_row_bytes must be >= 1")
    if isinstance(worker_count, bool) or worker_count < 1:
        raise ValueError("worker_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if concurrency_policy not in {"Allow", "Forbid", "Replace"}:
        raise ValueError("concurrency_policy must be Allow, Forbid, or Replace")
    if isinstance(starting_deadline_seconds, bool) or starting_deadline_seconds < 10:
        raise ValueError("starting_deadline_seconds must be >= 10")
    if isinstance(successful_history_limit, bool) or successful_history_limit < 0:
        raise ValueError("successful_history_limit must be >= 0")
    if isinstance(failed_history_limit, bool) or failed_history_limit < 0:
        raise ValueError("failed_history_limit must be >= 0")
    normalized_time_zone = str(time_zone or "").strip()
    if not normalized_time_zone or normalized_time_zone.startswith(("TZ=", "CRON_TZ=")):
        raise ValueError("time_zone must be a valid time zone name such as Etc/UTC")
    try:
        ZoneInfo(normalized_time_zone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("time_zone must be a valid time zone name such as Etc/UTC") from exc

    site_topic_schedule_count = expected_site_count * topics_per_site
    daily_run_count = int(site_topic_schedule_count * (24 / average_interval_hours))
    daily_url_budget = daily_run_count * average_urls_per_run
    daily_schedule_row_bytes = daily_run_count * average_schedule_row_bytes
    daily_runs_per_worker = (daily_run_count + worker_count - 1) // worker_count
    daily_rows_per_shard = (daily_run_count + shard_count - 1) // shard_count
    daily_bytes_per_shard = daily_rows_per_shard * average_schedule_row_bytes
    worker_pressure = "within_target" if daily_runs_per_worker <= 500 else "over_target"
    retained_history_rows = site_topic_schedule_count * (successful_history_limit + failed_history_limit)
    retained_history_bytes = retained_history_rows * average_schedule_row_bytes
    overlap_policy = {
        "Allow": "allow_overlapping_runs_for_same_site_topic",
        "Forbid": "skip_due_tick_when_previous_site_topic_run_is_active",
        "Replace": "replace_previous_site_topic_run_when_new_tick_is_due",
    }[concurrency_policy]

    return {
        "profile": GENERATED_RECURRING_SCHEDULE_CAPACITY_PLAN_PROFILE,
        "source": "generated_script_runs.recurring_schedule_capacity_plan",
        "schedule_model": "site_topic_recurring_generated_crawler_runs",
        "expected_site_count": expected_site_count,
        "topics_per_site": topics_per_site,
        "estimated_site_topic_schedule_count": site_topic_schedule_count,
        "average_interval_hours": average_interval_hours,
        "average_urls_per_run": average_urls_per_run,
        "estimated_daily_run_count": daily_run_count,
        "estimated_daily_url_budget": daily_url_budget,
        "average_schedule_row_bytes": average_schedule_row_bytes,
        "estimated_daily_schedule_row_bytes": daily_schedule_row_bytes,
        "estimated_daily_schedule_row_gibibytes": round(daily_schedule_row_bytes / (1024**3), 3),
        "cronjob_control_plane": {
            "profile": "kubernetes-cronjob-inspired-generated-schedule-control-plane-v1",
            "concurrency_policy": concurrency_policy,
            "overlap_policy": overlap_policy,
            "starting_deadline_seconds": starting_deadline_seconds,
            "missed_run_policy": "bound_catchup_window_and_count_missed_due_ticks",
            "time_zone": normalized_time_zone,
            "successful_history_limit": successful_history_limit,
            "failed_history_limit": failed_history_limit,
            "retained_history_row_count": retained_history_rows,
            "retained_history_bytes": retained_history_bytes,
            "retained_history_gibibytes": round(retained_history_bytes / (1024**3), 3),
            "scheduled_timestamp_field": "due_at_bucket",
        },
        "worker_assignment": {
            "worker_count": worker_count,
            "estimated_daily_runs_per_worker": daily_runs_per_worker,
            "assignment_policy": "site_topic_hash_to_worker_pool",
            "worker_pressure": worker_pressure,
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "site_hash_plus_topic_bucket_plus_due_day",
            "estimated_daily_rows_per_shard": daily_rows_per_shard,
            "estimated_daily_bytes_per_shard": daily_bytes_per_shard,
            "estimated_daily_mibibytes_per_shard": round(daily_bytes_per_shard / (1024**2), 3),
        },
        "schedule_row_shape": {
            "keys": ["site_id", "topic_bucket", "schedule_version", "due_at_bucket"],
            "values": ["script_id", "generated_spec_version", "last_success_bucket", "next_due_at", "priority_bucket"],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "schedule_boundaries": {
            "trigger_policy": "due_at_bucket_plus_site_topic_hash",
            "dedupe_key": "site_id_plus_topic_bucket_plus_schedule_version_plus_due_at_bucket",
            "cursor_policy": "compact_last_success_and_next_due_watermark",
            "cronjob_reference": "kubernetes_cronjob_concurrency_deadline_history_timezone",
            "learning_feedback_sink": "generated_script_runs_and_learning_export_snapshots",
            "promotion_gate": "manual_review_required_before_schedule_activation",
        },
        "limitations": [
            "capacity_plan_only",
            "cronjob_control_plane_only",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_run_launcher",
            "not_automation_request_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_monitoring_window_capacity_plan(
    *,
    expected_site_count: int,
    topics_per_site: int,
    monitoring_window_hours: int,
    average_interval_hours: int,
    average_urls_per_run: int,
    average_monitoring_row_bytes: int,
    worker_count: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_site_count, bool) or expected_site_count < 1:
        raise ValueError("expected_site_count must be >= 1")
    if isinstance(topics_per_site, bool) or topics_per_site < 1:
        raise ValueError("topics_per_site must be >= 1")
    if isinstance(monitoring_window_hours, bool) or monitoring_window_hours < 1:
        raise ValueError("monitoring_window_hours must be >= 1")
    if isinstance(average_interval_hours, bool) or average_interval_hours < 1:
        raise ValueError("average_interval_hours must be >= 1")
    if isinstance(average_urls_per_run, bool) or average_urls_per_run < 1:
        raise ValueError("average_urls_per_run must be >= 1")
    if isinstance(average_monitoring_row_bytes, bool) or average_monitoring_row_bytes < 1:
        raise ValueError("average_monitoring_row_bytes must be >= 1")
    if isinstance(worker_count, bool) or worker_count < 1:
        raise ValueError("worker_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    site_topic_schedule_count = expected_site_count * topics_per_site
    due_run_count = int(site_topic_schedule_count * (monitoring_window_hours / average_interval_hours))
    due_url_budget = due_run_count * average_urls_per_run
    monitoring_window_bytes = due_run_count * average_monitoring_row_bytes
    due_runs_per_worker = (due_run_count + worker_count - 1) // worker_count
    due_urls_per_worker = (due_url_budget + worker_count - 1) // worker_count
    due_rows_per_shard = (due_run_count + shard_count - 1) // shard_count
    due_bytes_per_shard = due_rows_per_shard * average_monitoring_row_bytes
    worker_pressure = "within_target" if due_runs_per_worker <= 500 else "over_target"

    return {
        "profile": "dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1",
        "source": "generated_script_runs.monitoring_window_capacity_plan",
        "monitoring_model": "site_topic_due_window_generated_crawler_monitoring",
        "expected_site_count": expected_site_count,
        "topics_per_site": topics_per_site,
        "estimated_site_topic_schedule_count": site_topic_schedule_count,
        "monitoring_window_hours": monitoring_window_hours,
        "average_interval_hours": average_interval_hours,
        "average_urls_per_run": average_urls_per_run,
        "estimated_due_run_count": due_run_count,
        "estimated_due_url_budget": due_url_budget,
        "average_monitoring_row_bytes": average_monitoring_row_bytes,
        "estimated_monitoring_window_bytes": monitoring_window_bytes,
        "estimated_monitoring_window_gibibytes": round(monitoring_window_bytes / (1024**3), 3),
        "worker_assignment": {
            "worker_count": worker_count,
            "estimated_due_runs_per_worker": due_runs_per_worker,
            "estimated_due_urls_per_worker": due_urls_per_worker,
            "assignment_policy": "site_topic_hash_to_worker_pool",
            "worker_pressure": worker_pressure,
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "site_hash_plus_topic_bucket_plus_due_window",
            "estimated_due_rows_per_shard": due_rows_per_shard,
            "estimated_due_bytes_per_shard": due_bytes_per_shard,
            "estimated_due_mibibytes_per_shard": round(due_bytes_per_shard / (1024**2), 3),
        },
        "monitoring_row_shape": {
            "keys": ["site_id", "topic_bucket", "due_window_start", "schedule_version"],
            "values": [
                "script_id",
                "generated_spec_version",
                "last_success_bucket",
                "next_due_at_bucket",
                "quality_gate_status",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "monitoring_boundaries": {
            "due_window_policy": "bounded_due_window_scan_by_site_topic_hash",
            "request_creation_policy": "operator_or_scheduler_must_create_requests_separately",
            "dedupe_key": "site_id_plus_topic_bucket_plus_schedule_version_plus_due_window_start",
            "quality_gate": "latest_generated_script_run_quality_before_schedule_activation",
            "learning_feedback_sink": "generated_script_runs_and_learning_export_snapshots",
        },
        "limitations": [
            "capacity_plan_only",
            "not_schedule_daemon",
            "not_due_window_scan_runtime",
            "not_automation_request_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _generated_monitoring_change_evidence_plan(
    *,
    expected_site_count: int,
    topics_per_site: int,
    retained_monitoring_window_count: int,
    average_runs_per_monitoring_window: int,
    drift_candidate_rate: float,
    average_change_evidence_row_bytes: int,
    shard_count: int,
) -> dict[str, object]:
    if isinstance(expected_site_count, bool) or expected_site_count < 1:
        raise ValueError("expected_site_count must be >= 1")
    if isinstance(topics_per_site, bool) or topics_per_site < 1:
        raise ValueError("topics_per_site must be >= 1")
    if isinstance(retained_monitoring_window_count, bool) or retained_monitoring_window_count < 1:
        raise ValueError("retained_monitoring_window_count must be >= 1")
    if isinstance(average_runs_per_monitoring_window, bool) or average_runs_per_monitoring_window < 1:
        raise ValueError("average_runs_per_monitoring_window must be >= 1")
    if isinstance(drift_candidate_rate, bool) or drift_candidate_rate <= 0 or drift_candidate_rate > 1:
        raise ValueError("drift_candidate_rate must be > 0 and <= 1")
    if isinstance(average_change_evidence_row_bytes, bool) or average_change_evidence_row_bytes < 1:
        raise ValueError("average_change_evidence_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    site_topic_monitor_count = expected_site_count * topics_per_site
    change_evidence_row_count = (
        site_topic_monitor_count * retained_monitoring_window_count * average_runs_per_monitoring_window
    )
    drift_review_candidate_count = int(change_evidence_row_count * drift_candidate_rate)
    change_evidence_bytes = change_evidence_row_count * average_change_evidence_row_bytes
    rows_per_shard = (change_evidence_row_count + shard_count - 1) // shard_count
    bytes_per_shard = rows_per_shard * average_change_evidence_row_bytes

    return {
        "profile": GENERATED_MONITORING_CHANGE_EVIDENCE_PLAN_PROFILE,
        "source": "generated_script_runs.monitoring_change_evidence_plan",
        "evidence_model": "compact_site_topic_monitoring_change_and_drift_evidence",
        "expected_site_count": expected_site_count,
        "topics_per_site": topics_per_site,
        "estimated_site_topic_monitor_count": site_topic_monitor_count,
        "retained_monitoring_window_count": retained_monitoring_window_count,
        "average_runs_per_monitoring_window": average_runs_per_monitoring_window,
        "estimated_change_evidence_row_count": change_evidence_row_count,
        "drift_candidate_rate": drift_candidate_rate,
        "estimated_drift_review_candidate_count": drift_review_candidate_count,
        "average_change_evidence_row_bytes": average_change_evidence_row_bytes,
        "estimated_change_evidence_bytes": change_evidence_bytes,
        "estimated_change_evidence_gibibytes": round(change_evidence_bytes / (1024**3), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "site_hash_plus_topic_bucket_plus_monitoring_window",
            "estimated_rows_per_shard": rows_per_shard,
            "estimated_bytes_per_shard": bytes_per_shard,
            "estimated_mibibytes_per_shard": round(bytes_per_shard / (1024**2), 3),
        },
        "change_evidence_row_shape": {
            "keys": ["site_id", "topic_bucket", "monitoring_window", "script_id", "generated_spec_version"],
            "values": [
                "content_change_bucket",
                "saved_information_delta_bucket",
                "schema_validation_delta_bucket",
                "selector_drift_bucket",
                "near_duplicate_rate_bucket",
                "quality_gate_status",
                "recommended_review_action",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "monitoring_change_boundaries": {
            "evidence_source": "latest_generated_script_runs_compact_summaries",
            "drift_policy": "windowed_aggregate_change_without_raw_page_text",
            "review_sink": "generated_learning_backlog_and_manual_review",
            "schedule_dependency": "recurring_schedule_capacity_plan_due_windows",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_drift_detector",
            "not_schedule_daemon",
            "not_due_window_scan_runtime",
            "not_automation_request_creation",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def _learning_backlog_item(script_id: int, run_summary: dict[str, object]) -> dict[str, object]:
    validation_summary = run_summary.get("validation_outcome_summary")
    saved_summary = run_summary.get("saved_information_summary")
    runtime_summary = run_summary.get("runtime_failure_summary")
    selector_summary = run_summary.get("selector_relocation_summary")
    acceptance_status = _generated_quality_acceptance_status(run_summary)

    failed_expectation_count = 0
    failed_quality_metric_count = 0
    failed_schema_field_count = 0
    if isinstance(validation_summary, dict):
        failed_expectation_count = _int_summary_value(validation_summary.get("failed_expectation_count")) or 0
        failed_quality_metric_count = _int_summary_value(validation_summary.get("failed_quality_metric_total_count")) or 0
        failed_schema_field_count = _int_summary_value(validation_summary.get("failed_schema_field_total_count")) or 0

    runtime_failed_trial_count = 0
    if isinstance(runtime_summary, dict):
        runtime_failed_trial_count = _int_summary_value(runtime_summary.get("failed_trial_count")) or 0

    saved_information_hit_rate = 0.0
    low_noise_readable_rate = 0.0
    near_duplicate_candidate_count = 0
    if isinstance(saved_summary, dict):
        trial_count = _int_summary_value(saved_summary.get("trial_count")) or 0
        structured_count = _int_summary_value(saved_summary.get("result_with_structured_fields_count")) or 0
        saved_record_count = _int_summary_value(saved_summary.get("saved_record_count")) or 0
        if trial_count:
            saved_information_hit_rate = round(min(trial_count, structured_count + saved_record_count) / trial_count, 2)
        readability_signal_count = _int_summary_value(saved_summary.get("readability_signal_count")) or 0
        low_noise_readable_count = _int_summary_value(saved_summary.get("low_noise_readable_count")) or 0
        if readability_signal_count:
            low_noise_readable_rate = round(low_noise_readable_count / readability_signal_count, 2)
        advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
        if isinstance(advisory, dict):
            near_duplicate_candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0

    selector_drift_failed_trial_count = 0
    if isinstance(selector_summary, dict):
        selector_drift_failed_trial_count = _int_summary_value(selector_summary.get("failed_trial_count")) or 0

    signals: list[str] = []
    recommended_focus: list[str] = []
    if failed_expectation_count > 0:
        signals.append("validation_failures")
    if failed_quality_metric_count > 0:
        signals.append("template_noise")
        recommended_focus.append("tighten_save_policy_template_noise")
    if failed_schema_field_count > 0:
        signals.append("schema_failures")
        recommended_focus.append("repair_schema_extraction")
    if runtime_failed_trial_count > 0:
        signals.append("runtime_failures")
        recommended_focus.append("stabilize_runtime_execution")
    if saved_information_hit_rate < 0.8:
        signals.append("saved_information_gap")
        recommended_focus.append("improve_saved_information_capture")
    if low_noise_readable_rate < 0.5:
        signals.append("low_noise_gap")
    if near_duplicate_candidate_count > 0:
        signals.append("near_duplicate_storage_pressure")
        recommended_focus.append("tighten_near_duplicate_storage_skip_policy")
    if selector_drift_failed_trial_count > 0:
        signals.append("selector_drift")
        recommended_focus.append("repair_selector_artifact")
    if not signals and acceptance_status == "accepted":
        signals.append("accepted_baseline")
        recommended_focus.append("monitor_quality_regression")

    learning_score = round(
        failed_expectation_count
        + failed_schema_field_count
        + runtime_failed_trial_count * 1.5
        + near_duplicate_candidate_count
        + selector_drift_failed_trial_count
        + (1.0 if saved_information_hit_rate < 0.8 else 0.0)
        + (1.0 if low_noise_readable_rate < 0.5 else 0.0)
        + (0.5 if acceptance_status == "accepted" and signals == ["accepted_baseline"] else 0.0),
        3,
    )
    if learning_score >= 6:
        priority = "critical"
    elif learning_score >= 3:
        priority = "high"
    elif learning_score > 0.5:
        priority = "medium"
    else:
        priority = "monitor"

    return {
        "script_id": script_id,
        "latest_run_id": _int_summary_value(run_summary.get("id")),
        "latest_acceptance_status": acceptance_status,
        "learning_priority": priority,
        "learning_score": learning_score,
        "signals": signals,
        "recommended_focus": recommended_focus,
        "evidence": {
            "failed_expectation_count": failed_expectation_count,
            "failed_quality_metric_count": failed_quality_metric_count,
            "failed_schema_field_count": failed_schema_field_count,
            "runtime_failed_trial_count": runtime_failed_trial_count,
            "saved_information_hit_rate": saved_information_hit_rate,
            "low_noise_readable_rate": low_noise_readable_rate,
            "near_duplicate_storage_skip_candidate_count": near_duplicate_candidate_count,
            "selector_drift_failed_trial_count": selector_drift_failed_trial_count,
        },
    }


def _browser_escalation_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    escalation_advisory_run_count = 0
    current_runtime_mode_counts: dict[str, int] = {}
    recommended_runtime_mode_counts: dict[str, int] = {}
    trigger_counts: dict[str, int] = {}
    reason_counts: dict[str, int] = {}

    for run_summary in run_summaries:
        summary = run_summary.get("browser_escalation_summary")
        if not isinstance(summary, dict):
            continue
        profiled_run_count += 1
        current_mode = _optional_str(summary.get("current_runtime_mode"))
        recommended_mode = _optional_str(summary.get("recommended_runtime_mode"))
        if recommended_mode is not None:
            escalation_advisory_run_count += 1
        _increment_profile_counter(current_runtime_mode_counts, current_mode)
        _increment_profile_counter(recommended_runtime_mode_counts, recommended_mode)
        _increment_profile_counter(trigger_counts, summary.get("trigger"))
        _increment_profile_counter_for_each(reason_counts, summary.get("reasons"))

    input_run_count = len(run_summaries)
    trigger_profiles = _profile_counter_items(trigger_counts, label="trigger")[:SCORECARD_PROFILE_ITEM_LIMIT]
    reason_profiles = _profile_counter_items(reason_counts, label="reason")[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": BROWSER_ESCALATION_SCORECARD_PROFILE,
        "source": "generated_script_runs.browser_escalation_summary",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "escalation_advisory_run_count": escalation_advisory_run_count,
        "current_runtime_mode_counts": dict(sorted(current_runtime_mode_counts.items())),
        "recommended_runtime_mode_counts": dict(sorted(recommended_runtime_mode_counts.items())),
        "trigger_counts": dict(sorted(trigger_counts.items())),
        "reason_counts": dict(sorted(reason_counts.items())),
        "recommended_runtime_mode_profiles": _profile_counter_items(
            recommended_runtime_mode_counts,
            label="runtime_mode",
        ),
        "trigger_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "trigger_profile_count": len(trigger_profiles),
        "trigger_profile_total_count": len(trigger_counts),
        "trigger_profile_truncated": len(trigger_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "trigger_profiles": trigger_profiles,
        "reason_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "reason_profile_count": len(reason_profiles),
        "reason_profile_total_count": len(reason_counts),
        "reason_profile_truncated": len(reason_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "reason_profiles": reason_profiles,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
            "raw_urls_not_returned",
        ],
    }


def _browser_trace_readiness_profile(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    trace_ready_run_count = 0
    failed_trace_run_count = 0
    action_count_total = 0
    failed_action_count_total = 0
    traced_trial_count_total = 0
    trial_count_total = 0
    tool_counts: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    readiness_counts: dict[str, int] = {}
    run_profiles: list[dict[str, object]] = []

    for run_summary in run_summaries:
        trace_summary = run_summary.get("browser_trace_summary")
        if not isinstance(trace_summary, dict):
            _increment_profile_counter(readiness_counts, "trace_missing")
            continue
        profiled_run_count += 1
        action_count = _non_negative_int(trace_summary.get("action_count"))
        failed_action_count = _non_negative_int(trace_summary.get("failed_action_count"))
        traced_trial_count = _non_negative_int(trace_summary.get("traced_trial_count"))
        trial_count = _non_negative_int(trace_summary.get("trial_count"))
        action_count_total += action_count
        failed_action_count_total += failed_action_count
        traced_trial_count_total += traced_trial_count
        trial_count_total += trial_count
        _increment_profile_counter_for_each(tool_counts, trace_summary.get("tool_names"))
        _increment_profile_counter_for_each(action_counts, trace_summary.get("action_names"))
        readiness_status = "trace_failed_actions" if failed_action_count > 0 else "trace_ready"
        if readiness_status == "trace_ready":
            trace_ready_run_count += 1
        else:
            failed_trace_run_count += 1
        _increment_profile_counter(readiness_counts, readiness_status)
        run_profiles.append(
            {
                "run_id": _int_summary_value(run_summary.get("id")),
                "script_id": _int_summary_value(run_summary.get("script_id")),
                "trace_readiness_status": readiness_status,
                "trial_count": trial_count,
                "traced_trial_count": traced_trial_count,
                "action_count": action_count,
                "failed_action_count": failed_action_count,
                "tool_count": _profile_value_count(trace_summary.get("tool_names")),
                "action_name_count": _profile_value_count(trace_summary.get("action_names")),
                "failed_actions_preview_count": _non_negative_int(trace_summary.get("failed_actions_preview_count")),
                "trace_digest_prefix": _optional_str(trace_summary.get("trace_digest"))[:16]
                if _optional_str(trace_summary.get("trace_digest")) is not None
                else None,
                "raw_trace_persisted": False,
                "raw_dom_snapshot_persisted": False,
                "raw_url_returned": False,
            }
        )

    input_run_count = len(run_summaries)
    tool_profiles = _profile_counter_items(tool_counts, label="tool_name")[:SCORECARD_PROFILE_ITEM_LIMIT]
    action_profiles = _profile_counter_items(action_counts, label="action")[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": BROWSER_TRACE_READINESS_PROFILE,
        "source": "generated_script_runs.browser_trace_summary",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "trace_ready_run_count": trace_ready_run_count,
        "failed_trace_run_count": failed_trace_run_count,
        "action_count_total": action_count_total,
        "failed_action_count_total": failed_action_count_total,
        "traced_trial_count_total": traced_trial_count_total,
        "trial_count_total": trial_count_total,
        "trace_coverage_rate": round(profiled_run_count / input_run_count, 4) if input_run_count else 0.0,
        "traced_trial_coverage_rate": round(traced_trial_count_total / trial_count_total, 4) if trial_count_total else 0.0,
        "readiness_counts": dict(sorted(readiness_counts.items())),
        "tool_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "tool_profile_count": len(tool_profiles),
        "tool_profile_total_count": len(tool_counts),
        "tool_profile_truncated": len(tool_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "tool_profiles": tool_profiles,
        "action_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "action_profile_count": len(action_profiles),
        "action_profile_total_count": len(action_counts),
        "action_profile_truncated": len(action_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "action_profiles": action_profiles,
        "run_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profile_count": len(run_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]),
        "run_profile_total_count": len(run_profiles),
        "run_profile_truncated": len(run_profiles) > SCORECARD_PROFILE_ITEM_LIMIT,
        "run_profiles": run_profiles[:SCORECARD_PROFILE_ITEM_LIMIT],
        "trace_artifact_contract": {
            "source_profile": BROWSER_TRACE_SUMMARY_PROFILE,
            "future_artifact_kind": "browser_trace_bundle_or_dom_snapshot_artifact",
            "artifact_key_reference": "generated_run_id_plus_trace_digest_prefix",
            "raw_trace_persisted": False,
            "raw_dom_snapshot_persisted": False,
            "raw_screenshot_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_playwright_trace_zip_store",
            "not_dom_snapshot_store",
            "not_screenshot_store",
            "not_artifact_writer",
            "not_functional_correctness_decision",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_trace_not_returned",
            "raw_dom_snapshot_not_returned",
            "raw_screenshots_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _selector_drift_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    field_profiles: dict[str, dict[str, int | set[int]]] = {}
    decision_counts: Counter[str] = Counter()
    similarity_buckets = {
        "high_gte_0_85": 0,
        "medium_gte_0_50": 0,
        "low_lt_0_50": 0,
        "missing": 0,
    }
    profiled_run_count = 0
    selector_artifact_run_count = 0
    selector_artifact_count = 0
    selector_fingerprint_count = 0
    fallback_selector_count = 0
    relocation_run_count = 0
    relocation_trial_count = 0
    relocation_evidence_count = 0
    candidate_count_total = 0
    for run in run_summaries:
        has_profile = False
        run_id = _int_summary_value(run.get("id")) or 0
        artifact_summary = run.get("selector_artifact_summary")
        if isinstance(artifact_summary, dict):
            has_profile = True
            selector_artifact_run_count += 1
            selector_artifact_count += _int_summary_value(artifact_summary.get("artifact_count")) or 0
            selector_fingerprint_count += _int_summary_value(artifact_summary.get("selector_fingerprint_count")) or 0
            fallback_selector_count += _int_summary_value(artifact_summary.get("fallback_selector_count")) or 0
            for field in _string_list(artifact_summary.get("fields")):
                profile = field_profiles.setdefault(
                    field,
                    {
                        "artifact_run_ids": set(),
                        "relocation_run_ids": set(),
                        "relocation_evidence_count": 0,
                    },
                )
                artifact_run_ids = profile["artifact_run_ids"]
                if isinstance(artifact_run_ids, set):
                    artifact_run_ids.add(run_id)
        relocation_summary = run.get("selector_relocation_summary")
        if isinstance(relocation_summary, dict):
            has_profile = True
            relocation_run_count += 1
            relocation_trial_count += _int_summary_value(relocation_summary.get("relocation_trial_count")) or 0
            relocation_evidence_count += _int_summary_value(relocation_summary.get("relocation_evidence_count")) or 0
            candidate_count_total += _int_summary_value(relocation_summary.get("candidate_count_total")) or 0
            for decision, count in (relocation_summary.get("decision_counts") or {}).items():
                if isinstance(decision, str):
                    decision_counts[decision] += _int_summary_value(count) or 0
            for bucket, count in (relocation_summary.get("similarity_buckets") or {}).items():
                if bucket in similarity_buckets:
                    similarity_buckets[bucket] += _int_summary_value(count) or 0
            evidence_count = _int_summary_value(relocation_summary.get("relocation_evidence_count")) or 0
            fields = _string_list(relocation_summary.get("fields"))
            for field in fields:
                profile = field_profiles.setdefault(
                    field,
                    {
                        "artifact_run_ids": set(),
                        "relocation_run_ids": set(),
                        "relocation_evidence_count": 0,
                    },
                )
                relocation_run_ids = profile["relocation_run_ids"]
                if isinstance(relocation_run_ids, set):
                    relocation_run_ids.add(run_id)
                profile["relocation_evidence_count"] = int(profile["relocation_evidence_count"]) + max(
                    1,
                    evidence_count // max(len(fields), 1),
                )
        if has_profile:
            profiled_run_count += 1

    field_profile_items = [
        {
            "field": field,
            "artifact_run_count": len(profile["artifact_run_ids"]) if isinstance(profile["artifact_run_ids"], set) else 0,
            "relocation_run_count": len(profile["relocation_run_ids"])
            if isinstance(profile["relocation_run_ids"], set)
            else 0,
            "relocation_evidence_count": int(profile["relocation_evidence_count"]),
        }
        for field, profile in field_profiles.items()
    ]
    field_profile_items.sort(
        key=lambda item: (
            -int(item["relocation_evidence_count"]),
            -int(item["artifact_run_count"]),
            str(item["field"]),
        )
    )
    bounded_field_profiles = field_profile_items[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": SELECTOR_DRIFT_SCORECARD_PROFILE,
        "source": "generated_script_runs.selector_artifact_summary_and_selector_relocation_summary",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "selector_artifact_run_count": selector_artifact_run_count,
        "selector_artifact_count": selector_artifact_count,
        "selector_artifact_field_count": len(field_profiles),
        "selector_fingerprint_count": selector_fingerprint_count,
        "fallback_selector_count": fallback_selector_count,
        "relocation_run_count": relocation_run_count,
        "relocation_trial_count": relocation_trial_count,
        "relocation_evidence_count": relocation_evidence_count,
        "candidate_count_total": candidate_count_total,
        "decision_counts": dict(sorted(decision_counts.items())),
        "similarity_buckets": similarity_buckets,
        "accepted_count": decision_counts.get("accepted", 0),
        "needs_review_count": decision_counts.get("needs_review", 0),
        "rejected_count": decision_counts.get("rejected", 0),
        "field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profile_count": len(bounded_field_profiles),
        "field_profile_total_count": len(field_profile_items),
        "field_profile_truncated": len(field_profile_items) > SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profiles": bounded_field_profiles,
        "limitations": [
            "compact_scorecard_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }


def _selector_robustness_scorecard(rows: list[GeneratedScriptRun]) -> dict[str, object]:
    profiled_run_count = 0
    artifact_count = 0
    primary_selector_count = 0
    robust_artifact_count = 0
    fallback_selector_count = 0
    selector_fingerprint_count = 0
    risk_counts: Counter[str] = Counter()
    field_profiles: dict[str, dict[str, int]] = {}
    for row in rows:
        generation = getattr(row, "generation_json", None)
        if not isinstance(generation, dict):
            continue
        artifacts = _generation_selector_artifact_payload(generation)
        if not artifacts:
            continue
        profiled_run_count += 1
        for artifact in artifacts:
            if not isinstance(artifact, dict):
                continue
            artifact_count += 1
            field = _optional_str(artifact.get("field")) or "unknown"
            profile = field_profiles.setdefault(
                field,
                {
                    "artifact_count": 0,
                    "robust_artifact_count": 0,
                    "risk_count": 0,
                    "fallback_selector_count": 0,
                    "selector_fingerprint_count": 0,
                },
            )
            profile["artifact_count"] += 1
            primary_selector = _optional_str(artifact.get("primary_selector"))
            if primary_selector is not None:
                primary_selector_count += 1
            fallbacks = _list_field(artifact, "fallback_selectors")
            fallback_selector_count += len(fallbacks)
            profile["fallback_selector_count"] += len(fallbacks)
            if _optional_str(artifact.get("selector_fingerprint")) is not None:
                selector_fingerprint_count += 1
                profile["selector_fingerprint_count"] += 1
            artifact_risks = _selector_artifact_robustness_risks(artifact)
            for risk in artifact_risks:
                risk_counts[risk] += 1
            profile["risk_count"] += len(artifact_risks)
            if not artifact_risks:
                robust_artifact_count += 1
                profile["robust_artifact_count"] += 1

    field_profile_items = [
        {
            "field": field,
            **profile,
        }
        for field, profile in field_profiles.items()
    ]
    field_profile_items.sort(
        key=lambda item: (
            -int(item["risk_count"]),
            -int(item["artifact_count"]),
            str(item["field"]),
        )
    )
    bounded_field_profiles = field_profile_items[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": SELECTOR_ROBUSTNESS_SCORECARD_PROFILE,
        "source": "generated_script_runs.generation_json.selector_artifacts",
        "input_run_count": len(rows),
        "profiled_run_count": profiled_run_count,
        "selector_artifact_count": artifact_count,
        "primary_selector_count": primary_selector_count,
        "selector_fingerprint_count": selector_fingerprint_count,
        "fallback_selector_count": fallback_selector_count,
        "robust_artifact_count": robust_artifact_count,
        "robust_artifact_rate": round(robust_artifact_count / artifact_count, 4) if artifact_count else 0.0,
        "risk_counts": dict(sorted(risk_counts.items())),
        "field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profile_count": len(bounded_field_profiles),
        "field_profile_total_count": len(field_profile_items),
        "field_profile_truncated": len(field_profile_items) > SCORECARD_PROFILE_ITEM_LIMIT,
        "field_profiles": bounded_field_profiles,
        "robustness_policy": {
            "reference": "robula_plus_scrapling_selector_artifacts",
            "requires_primary_selector": True,
            "requires_selector_fingerprint": True,
            "requires_fallback_selector": True,
            "minimum_confidence_threshold": 0.7,
            "raw_selectors_returned": False,
        },
        "limitations": [
            "compact_scorecard_only",
            "heuristic_selector_lint_only",
            "not_robula_xpath_generator",
            "not_scrapling_automatch_runtime",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }


def _selector_artifact_robustness_risks(artifact: dict[str, object]) -> list[str]:
    risks: list[str] = []
    primary_selector = _optional_str(artifact.get("primary_selector"))
    if primary_selector is None:
        risks.append("missing_primary_selector")
    else:
        if _selector_looks_absolute_xpath(primary_selector):
            risks.append("absolute_xpath_selector")
        if _selector_looks_positional(primary_selector):
            risks.append("positional_selector")
        if _selector_looks_dynamic_token_heavy(primary_selector):
            risks.append("dynamic_token_selector")
    if not _list_field(artifact, "fallback_selectors"):
        risks.append("missing_fallback_selector")
    if _optional_str(artifact.get("selector_fingerprint")) is None:
        risks.append("missing_selector_fingerprint")
    if _optional_str(artifact.get("dom_region")) is None:
        risks.append("missing_dom_region")
    threshold = _float_payload_value(artifact.get("confidence_threshold"))
    if threshold is None:
        risks.append("missing_confidence_threshold")
    elif threshold < 0.7:
        risks.append("low_confidence_threshold")
    return list(dict.fromkeys(risks))


def _selector_looks_absolute_xpath(selector: str) -> bool:
    normalized = selector.strip()
    return normalized.startswith("/") or normalized.startswith("(//")


def _selector_looks_positional(selector: str) -> bool:
    lowered = selector.lower()
    return ":nth-" in lowered or bool(_selector_xpath_position_pattern(lowered))


def _selector_xpath_position_pattern(selector: str) -> bool:
    return any(marker in selector for marker in ("[1]", "[2]", "[3]", "position()"))


def _selector_looks_dynamic_token_heavy(selector: str) -> bool:
    tokens = [
        token.strip(" .#[]='\"")
        for token in selector.replace(">", " ").replace("+", " ").replace("~", " ").split()
    ]
    dynamic_tokens = 0
    for token in tokens:
        lowered = token.lower()
        if not lowered:
            continue
        digit_count = sum(1 for character in lowered if character.isdigit())
        if "__" in lowered or digit_count >= 4 or any(prefix in lowered for prefix in ("css-", "jsx-", "sc-", "chakra-", "mantine-")):
            dynamic_tokens += 1
    return dynamic_tokens >= 2


def _ai_call_usage_scorecard(
    rows: list[GeneratedScriptRun],
    *,
    token_budget: int | None = None,
    input_token_price_usd_per_million: float | None = None,
    output_token_price_usd_per_million: float | None = None,
) -> dict[str, object]:
    profiled_run_count = 0
    ai_call_count = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_tokens = 0
    total_attempt_count = 0
    total_duration_ms = 0
    response_cache_observed_count = 0
    response_cache_hit_count = 0
    response_cache_write_count = 0
    response_cache_provider_skip_count = 0
    prompt_profiles: dict[str, dict[str, int]] = {}
    stage_profiles: dict[str, dict[str, int]] = {}
    model_profiles: dict[str, dict[str, int]] = {}
    top_token_calls: list[dict[str, object]] = []

    for row in rows:
        run_call_count = 0
        for stage, ai_call in _iter_run_ai_calls(row):
            usage = ai_call.get("usage")
            if not isinstance(usage, dict):
                usage = {}
            input_tokens = _non_negative_int(usage.get("input_tokens"))
            output_tokens = _non_negative_int(usage.get("output_tokens"))
            call_total_tokens = _non_negative_int(usage.get("total_tokens"))
            if call_total_tokens == 0:
                call_total_tokens = input_tokens + output_tokens
            attempts = _non_negative_int(ai_call.get("attempt_count"))
            duration_ms = _non_negative_int(ai_call.get("duration_ms"))
            response_cache = ai_call.get("response_cache")
            if isinstance(response_cache, dict):
                response_cache_observed_count += 1
                if response_cache.get("cache_hit") is True:
                    response_cache_hit_count += 1
                if response_cache.get("cache_write") is True:
                    response_cache_write_count += 1
                if response_cache.get("provider_call_skipped") is True:
                    response_cache_provider_skip_count += 1
            ai_call_count += 1
            run_call_count += 1
            total_input_tokens += input_tokens
            total_output_tokens += output_tokens
            total_tokens += call_total_tokens
            total_attempt_count += attempts
            total_duration_ms += duration_ms
            _add_ai_call_profile(prompt_profiles, _optional_str(ai_call.get("prompt_key")), call_total_tokens)
            _add_ai_call_profile(stage_profiles, stage, call_total_tokens)
            _add_ai_call_profile(model_profiles, _optional_str(ai_call.get("model")), call_total_tokens)
            top_token_calls.append(
                {
                    "run_id": getattr(row, "id", None),
                    "stage": stage,
                    "prompt_key": _optional_str(ai_call.get("prompt_key")),
                    "model": _optional_str(ai_call.get("model")),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": call_total_tokens,
                    "attempt_count": attempts,
                    "duration_ms": duration_ms,
                }
            )
        if run_call_count:
            profiled_run_count += 1

    input_run_count = len(rows)
    top_token_call_total_count = len(top_token_calls)
    prompt_key_profile_total_count = len(prompt_profiles)
    prompt_key_profiles = _ai_call_profile_items(
        prompt_profiles,
        label="prompt_key",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    stage_profile_total_count = len(stage_profiles)
    stage_profile_items = _ai_call_profile_items(
        stage_profiles,
        label="stage",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    model_profile_total_count = len(model_profiles)
    model_profile_items = _ai_call_profile_items(
        model_profiles,
        label="model",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    top_token_calls = sorted(
        top_token_calls,
        key=lambda item: (
            -int(item["total_tokens"]) if isinstance(item.get("total_tokens"), int) else 0,
            str(item.get("stage") or ""),
            str(item.get("prompt_key") or ""),
            int(item["run_id"]) if isinstance(item.get("run_id"), int) else 0,
        ),
    )[:AI_CALL_USAGE_TOP_TOKEN_CALL_LIMIT]
    return {
        "profile": AI_CALL_USAGE_SCORECARD_PROFILE,
        "source": "generated_script_runs.profile_generation_sample_summary_ai_call",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "ai_call_count": ai_call_count,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_tokens": total_tokens,
        "total_attempt_count": total_attempt_count,
        "total_duration_ms": total_duration_ms,
        "average_total_tokens_per_profiled_run": round(total_tokens / profiled_run_count, 2) if profiled_run_count else 0.0,
        "token_budget_summary": _ai_call_token_budget_summary(
            total_tokens=total_tokens,
            token_budget=token_budget,
        ),
        "price_estimate_summary": _ai_call_price_estimate_summary(
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            input_token_price_usd_per_million=input_token_price_usd_per_million,
            output_token_price_usd_per_million=output_token_price_usd_per_million,
        ),
        "response_cache_summary": _ai_call_response_cache_summary(
            ai_call_count=ai_call_count,
            observed_count=response_cache_observed_count,
            hit_count=response_cache_hit_count,
            write_count=response_cache_write_count,
            provider_skip_count=response_cache_provider_skip_count,
        ),
        "prompt_key_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "prompt_key_profile_count": len(prompt_key_profiles),
        "prompt_key_profile_total_count": prompt_key_profile_total_count,
        "prompt_key_profile_truncated": prompt_key_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "prompt_key_profiles": prompt_key_profiles,
        "stage_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "stage_profile_count": len(stage_profile_items),
        "stage_profile_total_count": stage_profile_total_count,
        "stage_profile_truncated": stage_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "stage_profiles": stage_profile_items,
        "model_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "model_profile_count": len(model_profile_items),
        "model_profile_total_count": model_profile_total_count,
        "model_profile_truncated": model_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "model_profiles": model_profile_items,
        "top_token_call_limit": AI_CALL_USAGE_TOP_TOKEN_CALL_LIMIT,
        "top_token_call_count": len(top_token_calls),
        "top_token_call_truncated": top_token_call_total_count > AI_CALL_USAGE_TOP_TOKEN_CALL_LIMIT,
        "top_token_call_profiles": top_token_calls,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "token_usage_only",
            "recent_window_token_budget_scorecard",
            "response_cache_observation_only",
            "top_token_calls_bounded",
            "operator_supplied_price_estimate_only",
            "not_authoritative_price_estimate",
            "not_budget_enforcement",
            "single_process_response_cache_only",
            "not_persistent_prompt_cache",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
        ],
}


def _prompt_model_evaluation_scorecard(
    rows: list[GeneratedScriptRun],
    *,
    profile_item_limit: int = SCORECARD_PROFILE_ITEM_LIMIT,
) -> dict[str, object]:
    if profile_item_limit < 1:
        profile_item_limit = SCORECARD_PROFILE_ITEM_LIMIT
    acceptance_status_counts: Counter[str] = Counter()
    prompt_model_profiles: dict[tuple[str, str, str, str], dict[str, object]] = {}
    input_run_count = len(rows)
    profiled_run_keys: set[object] = set()
    ai_call_count = 0
    attributed_ai_call_count = 0
    unattributed_ai_call_count = 0
    benchmark_score_run_count = 0
    benchmark_dataset_run_count = 0
    benchmark_total = 0
    benchmark_passed = 0
    benchmark_failed = 0
    repair_attempted_run_count = 0
    total_repair_attempt_count = 0
    evaluation_repair_cycle_count = 0

    for index, row in enumerate(rows):
        run_key = _generated_run_profile_key(row, index)
        acceptance_status = _generated_run_acceptance_status_bucket(row)
        acceptance_status_counts[acceptance_status] += 1
        benchmark_score = _generated_run_benchmark_score(row)
        if benchmark_score["has_score"]:
            benchmark_score_run_count += 1
            benchmark_total += int(benchmark_score["total"])
            benchmark_passed += int(benchmark_score["passed"])
            benchmark_failed += int(benchmark_score["failed"])
        if _generated_run_has_benchmark_dataset(row):
            benchmark_dataset_run_count += 1
        repair_pressure = _generated_run_repair_pressure(row)
        run_repair_attempt_count = repair_pressure["total_repair_attempt_count"]
        if run_repair_attempt_count:
            repair_attempted_run_count += 1
        total_repair_attempt_count += run_repair_attempt_count
        evaluation_repair_cycle_count += repair_pressure["evaluation_repair_cycle_count"]
        attributed_profile_keys_for_run: set[tuple[str, str, str, str]] = set()

        for stage, ai_call in _iter_run_ai_calls(row):
            ai_call_count += 1
            prompt_key = _optional_str(ai_call.get("prompt_key"))
            model = _optional_str(ai_call.get("model")) or _optional_str(getattr(row, "model", None))
            if prompt_key is None or model is None:
                unattributed_ai_call_count += 1
                continue
            attributed_ai_call_count += 1
            prompt_version = _optional_str(ai_call.get("prompt_version")) or "unknown"
            prompt_schema_name = _optional_str(ai_call.get("prompt_schema_name")) or "unknown"
            profile_key = (prompt_key, prompt_version, prompt_schema_name, model)
            profile = prompt_model_profiles.setdefault(
                profile_key,
                {
                    "prompt_key": prompt_key,
                    "prompt_version": prompt_version,
                    "prompt_schema_name": prompt_schema_name,
                    "model": model,
                    "run_count": 0,
                    "ai_call_count": 0,
                    "stages": set(),
                    "acceptance_status_counts": Counter(),
                    "benchmark_score_run_count": 0,
                    "benchmark_total": 0,
                    "benchmark_passed": 0,
                    "benchmark_failed": 0,
                    "repair_attempted_run_count": 0,
                    "total_repair_attempt_count": 0,
                    "evaluation_repair_cycle_count": 0,
                    "total_input_tokens": 0,
                    "total_output_tokens": 0,
                    "total_tokens": 0,
                    "total_attempt_count": 0,
                    "total_duration_ms": 0,
                    "response_cache_observed_count": 0,
                    "cache_hit_count": 0,
                    "cache_write_count": 0,
                    "provider_call_skipped_count": 0,
                },
            )
            usage = ai_call.get("usage")
            if not isinstance(usage, dict):
                usage = {}
            input_tokens = _non_negative_int(usage.get("input_tokens"))
            output_tokens = _non_negative_int(usage.get("output_tokens"))
            call_total_tokens = _non_negative_int(usage.get("total_tokens"))
            if call_total_tokens == 0:
                call_total_tokens = input_tokens + output_tokens
            profile["ai_call_count"] = int(profile["ai_call_count"]) + 1
            profile["total_input_tokens"] = int(profile["total_input_tokens"]) + input_tokens
            profile["total_output_tokens"] = int(profile["total_output_tokens"]) + output_tokens
            profile["total_tokens"] = int(profile["total_tokens"]) + call_total_tokens
            profile["total_attempt_count"] = int(profile["total_attempt_count"]) + _non_negative_int(
                ai_call.get("attempt_count")
            )
            profile["total_duration_ms"] = int(profile["total_duration_ms"]) + _non_negative_int(
                ai_call.get("duration_ms")
            )
            stages = profile["stages"]
            if isinstance(stages, set):
                stages.add(stage)
            response_cache = ai_call.get("response_cache")
            if isinstance(response_cache, dict):
                profile["response_cache_observed_count"] = int(profile["response_cache_observed_count"]) + 1
                if response_cache.get("cache_hit") is True:
                    profile["cache_hit_count"] = int(profile["cache_hit_count"]) + 1
                if response_cache.get("cache_write") is True:
                    profile["cache_write_count"] = int(profile["cache_write_count"]) + 1
                if response_cache.get("provider_call_skipped") is True:
                    profile["provider_call_skipped_count"] = int(profile["provider_call_skipped_count"]) + 1
            if profile_key in attributed_profile_keys_for_run:
                continue
            attributed_profile_keys_for_run.add(profile_key)
            profile["run_count"] = int(profile["run_count"]) + 1
            status_counter = profile["acceptance_status_counts"]
            if isinstance(status_counter, Counter):
                status_counter[acceptance_status] += 1
            if benchmark_score["has_score"]:
                profile["benchmark_score_run_count"] = int(profile["benchmark_score_run_count"]) + 1
                profile["benchmark_total"] = int(profile["benchmark_total"]) + int(benchmark_score["total"])
                profile["benchmark_passed"] = int(profile["benchmark_passed"]) + int(benchmark_score["passed"])
                profile["benchmark_failed"] = int(profile["benchmark_failed"]) + int(benchmark_score["failed"])
            if run_repair_attempt_count:
                profile["repair_attempted_run_count"] = int(profile["repair_attempted_run_count"]) + 1
            profile["total_repair_attempt_count"] = (
                int(profile["total_repair_attempt_count"]) + run_repair_attempt_count
            )
            profile["evaluation_repair_cycle_count"] = (
                int(profile["evaluation_repair_cycle_count"]) + repair_pressure["evaluation_repair_cycle_count"]
            )
            profiled_run_keys.add(run_key)

    profile_items = [
        _serialize_prompt_model_evaluation_profile(profile)
        for profile in prompt_model_profiles.values()
    ]
    profile_items = sorted(
        profile_items,
        key=lambda item: (
            str(item.get("prompt_key") or ""),
            str(item.get("prompt_version") or ""),
            str(item.get("prompt_schema_name") or ""),
            str(item.get("model") or ""),
        ),
    )
    prompt_model_profile_total_count = len(profile_items)
    bounded_profile_items = profile_items[:profile_item_limit]
    return {
        "profile": PROMPT_MODEL_EVALUATION_SCORECARD_PROFILE,
        "source": "generated_script_runs.ai_call_usage_acceptance_benchmark_repair_evidence",
        "input_run_count": input_run_count,
        "profiled_run_count": len(profiled_run_keys),
        "unprofiled_run_count": input_run_count - len(profiled_run_keys),
        "ai_call_count": ai_call_count,
        "attributed_ai_call_count": attributed_ai_call_count,
        "unattributed_ai_call_count": unattributed_ai_call_count,
        "acceptance_status_counts": dict(sorted(acceptance_status_counts.items())),
        "benchmark_summary": {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-benchmark-summary-v1",
            "benchmark_score_run_count": benchmark_score_run_count,
            "benchmark_dataset_run_count": benchmark_dataset_run_count,
            "benchmark_total": benchmark_total,
            "benchmark_passed": benchmark_passed,
            "benchmark_failed": benchmark_failed,
            "benchmark_pass_rate": round(benchmark_passed / benchmark_total, 4) if benchmark_total else None,
            "holdout_evidence": "present" if benchmark_dataset_run_count else "missing_or_inline_only",
        },
        "repair_pressure_summary": {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-repair-pressure-summary-v1",
            "repair_attempted_run_count": repair_attempted_run_count,
            "total_repair_attempt_count": total_repair_attempt_count,
            "evaluation_repair_cycle_count": evaluation_repair_cycle_count,
        },
        "prompt_model_profile_limit": profile_item_limit,
        "prompt_model_profile_count": len(bounded_profile_items),
        "prompt_model_profile_total_count": prompt_model_profile_total_count,
        "prompt_model_profile_truncated": prompt_model_profile_total_count > profile_item_limit,
        "prompt_model_profiles": bounded_profile_items,
        "governance_readiness": {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-governance-readiness-v1",
            "versioned_prompt_model_profile_count": sum(
                1
                for item in profile_items
                if item.get("prompt_version") != "unknown" and item.get("prompt_schema_name") != "unknown"
            ),
            "benchmark_backed_prompt_model_profile_count": sum(
                1 for item in profile_items if int(item.get("benchmark_score_run_count") or 0) > 0
            ),
            "rollback_decision_source": "compact_recent_run_scorecard_only",
            "offline_replay_status": "not_configured",
            "holdout_dataset_status": "present" if benchmark_dataset_run_count else "missing",
        },
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "prompt_model_version_metadata_only",
            "benchmark_score_summary_only",
            "holdout_dataset_presence_only",
            "not_offline_replay_executor",
            "not_model_registry",
            "not_prompt_rollout_controller",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _serialize_prompt_model_evaluation_profile(profile: dict[str, object]) -> dict[str, object]:
    status_counts = profile.get("acceptance_status_counts")
    if not isinstance(status_counts, Counter):
        status_counts = Counter()
    stages = profile.get("stages")
    stage_values = sorted(stages) if isinstance(stages, set) else []
    benchmark_total = int(profile.get("benchmark_total") or 0)
    benchmark_passed = int(profile.get("benchmark_passed") or 0)
    return {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-profile-v1",
        "prompt_key": profile.get("prompt_key"),
        "prompt_version": profile.get("prompt_version"),
        "prompt_schema_name": profile.get("prompt_schema_name"),
        "model": profile.get("model"),
        "stage_count": len(stage_values),
        "stages": stage_values,
        "run_count": int(profile.get("run_count") or 0),
        "ai_call_count": int(profile.get("ai_call_count") or 0),
        "acceptance_status_counts": dict(sorted(status_counts.items())),
        "accepted_run_count": int(status_counts.get("accepted", 0)),
        "needs_review_run_count": int(status_counts.get("needs_review", 0)),
        "rejected_run_count": int(status_counts.get("rejected", 0)),
        "other_acceptance_run_count": int(status_counts.get("other", 0)),
        "unknown_acceptance_run_count": int(status_counts.get("unknown", 0)),
        "benchmark_score_run_count": int(profile.get("benchmark_score_run_count") or 0),
        "benchmark_total": benchmark_total,
        "benchmark_passed": benchmark_passed,
        "benchmark_failed": int(profile.get("benchmark_failed") or 0),
        "benchmark_pass_rate": round(benchmark_passed / benchmark_total, 4) if benchmark_total else None,
        "repair_attempted_run_count": int(profile.get("repair_attempted_run_count") or 0),
        "total_repair_attempt_count": int(profile.get("total_repair_attempt_count") or 0),
        "evaluation_repair_cycle_count": int(profile.get("evaluation_repair_cycle_count") or 0),
        "total_input_tokens": int(profile.get("total_input_tokens") or 0),
        "total_output_tokens": int(profile.get("total_output_tokens") or 0),
        "total_tokens": int(profile.get("total_tokens") or 0),
        "total_attempt_count": int(profile.get("total_attempt_count") or 0),
        "total_duration_ms": int(profile.get("total_duration_ms") or 0),
        "response_cache_observed_count": int(profile.get("response_cache_observed_count") or 0),
        "cache_hit_count": int(profile.get("cache_hit_count") or 0),
        "cache_write_count": int(profile.get("cache_write_count") or 0),
        "provider_call_skipped_count": int(profile.get("provider_call_skipped_count") or 0),
        "experiment_readiness": (
            "benchmark_backed"
            if int(profile.get("benchmark_score_run_count") or 0) > 0
            else "needs_holdout_or_replay_evidence"
        ),
    }


def _generated_run_profile_key(row: GeneratedScriptRun, index: int) -> object:
    run_id = getattr(row, "id", None)
    if run_id is not None:
        return ("run_id", run_id)
    return ("input_index", index)


def _generated_run_acceptance_status_bucket(row: GeneratedScriptRun) -> str:
    status = _optional_str(getattr(row, "acceptance_status", None))
    if status is None:
        evaluation = getattr(row, "evaluation_json", None)
        if isinstance(evaluation, dict):
            acceptance = evaluation.get("acceptance")
            if isinstance(acceptance, dict):
                status = _optional_str(acceptance.get("status"))
    if status in {"accepted", "needs_review", "rejected"}:
        return status
    if status is None:
        return "unknown"
    return "other"


def _generated_run_benchmark_score(row: GeneratedScriptRun) -> dict[str, object]:
    evaluation = getattr(row, "evaluation_json", None)
    if not isinstance(evaluation, dict):
        return {"has_score": False, "total": 0, "passed": 0, "failed": 0}
    score = evaluation.get("benchmark_score")
    if not isinstance(score, dict):
        return {"has_score": False, "total": 0, "passed": 0, "failed": 0}
    passed = _int_summary_value(score.get("passed")) or 0
    failed = _int_summary_value(score.get("failed")) or 0
    total = _int_summary_value(score.get("total")) or passed + failed
    return {
        "has_score": True,
        "total": total,
        "passed": passed,
        "failed": failed,
    }


def _generated_run_has_benchmark_dataset(row: GeneratedScriptRun) -> bool:
    evaluation = getattr(row, "evaluation_json", None)
    if not isinstance(evaluation, dict):
        return False
    return _int_summary_value(evaluation.get("benchmark_dataset_id")) is not None


def _generated_run_repair_pressure(row: GeneratedScriptRun) -> dict[str, int]:
    generation = getattr(row, "generation_json", None)
    if not isinstance(generation, dict):
        generation = {}
    evaluation = getattr(row, "evaluation_json", None)
    if not isinstance(evaluation, dict):
        evaluation = {}
    repair_summary = _serialize_repair_attempt_summary(generation=generation, evaluation=evaluation)
    if not isinstance(repair_summary, dict):
        return {"total_repair_attempt_count": 0, "evaluation_repair_cycle_count": 0}
    return {
        "total_repair_attempt_count": _int_summary_value(repair_summary.get("total_repair_attempt_count")) or 0,
        "evaluation_repair_cycle_count": _int_summary_value(repair_summary.get("evaluation_repair_cycle_count")) or 0,
    }


def _prompt_model_rollback_advisory_preview(rows: list[GeneratedScriptRun]) -> dict[str, object]:
    scorecard = _prompt_model_evaluation_scorecard(
        rows,
        profile_item_limit=max(SCORECARD_PROFILE_ITEM_LIMIT * 5, SCORECARD_PROFILE_ITEM_LIMIT),
    )
    profiles = [
        profile
        for profile in scorecard.get("prompt_model_profiles", [])
        if isinstance(profile, dict)
    ]
    baseline_profiles: dict[tuple[str, str, str], dict[str, object]] = {}
    for profile in profiles:
        profile_key = _prompt_model_rollout_group_key(profile)
        if profile_key is None:
            continue
        if _prompt_model_profile_signal(profile) <= 0:
            continue
        current = baseline_profiles.get(profile_key)
        if current is None or _prompt_model_profile_quality_rank(profile) > _prompt_model_profile_quality_rank(current):
            baseline_profiles[profile_key] = profile

    advisory_items: list[dict[str, object]] = []
    for profile in profiles:
        trigger_reasons = _prompt_model_rollback_trigger_reasons(profile)
        if not trigger_reasons:
            continue
        profile_key = _prompt_model_rollout_group_key(profile)
        candidate = baseline_profiles.get(profile_key) if profile_key is not None else None
        if candidate is profile or candidate == profile:
            candidate = None
        advisory_items.append(
            _serialize_prompt_model_rollback_advisory_item(
                profile=profile,
                baseline_profile=candidate,
                trigger_reasons=trigger_reasons,
            )
        )

    advisory_items = sorted(
        advisory_items,
        key=lambda item: (
            -int(item.get("rollback_priority_score") or 0),
            str(item.get("prompt_key") or ""),
            str(item.get("prompt_version") or ""),
            str(item.get("model") or ""),
        ),
    )
    advisory_total_count = len(advisory_items)
    bounded_items = advisory_items[:SCORECARD_PROFILE_ITEM_LIMIT]
    action_counts: Counter[str] = Counter(str(item.get("recommended_action") or "review") for item in advisory_items)
    return {
        "profile": PROMPT_MODEL_ROLLBACK_ADVISORY_PROFILE,
        "source": "generated_script_runs.prompt_model_evaluation_scorecard",
        "input_run_count": scorecard.get("input_run_count", 0),
        "evaluated_prompt_model_profile_count": len(profiles),
        "advisory_item_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "advisory_item_count": len(bounded_items),
        "advisory_item_total_count": advisory_total_count,
        "advisory_item_truncated": advisory_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "advisory_action_counts": dict(sorted(action_counts.items())),
        "advisory_items": bounded_items,
        "policy": {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-policy-v1",
            "minimum_profile_run_count": 1,
            "benchmark_pass_rate_block_threshold": 0.5,
            "acceptance_failure_rate_block_threshold": 0.5,
            "repair_attempt_pressure_threshold": 2,
            "baseline_scope": "same_prompt_key_schema_model",
            "preview_only": True,
            "writes_rollout_decision": False,
        },
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "read_only_rollback_advisory_preview",
            "recent_runs_only",
            "compact_prompt_model_profiles_only",
            "heuristic_thresholds_only",
            "not_offline_replay_executor",
            "not_model_registry",
            "not_prompt_rollout_controller",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_rollout_group_key(profile: dict[str, object]) -> tuple[str, str, str] | None:
    prompt_key = _optional_str(profile.get("prompt_key"))
    prompt_schema_name = _optional_str(profile.get("prompt_schema_name"))
    model = _optional_str(profile.get("model"))
    if prompt_key is None or prompt_schema_name is None or model is None:
        return None
    return prompt_key, prompt_schema_name, model


def _prompt_model_profile_signal(profile: dict[str, object]) -> int:
    return (
        int(profile.get("accepted_run_count") or 0)
        + int(profile.get("needs_review_run_count") or 0)
        + int(profile.get("rejected_run_count") or 0)
        + int(profile.get("benchmark_score_run_count") or 0)
    )


def _prompt_model_profile_quality_rank(profile: dict[str, object]) -> tuple[float, int, int, int, int, str]:
    pass_rate = profile.get("benchmark_pass_rate")
    pass_rate_value = float(pass_rate) if isinstance(pass_rate, (int, float)) else -1.0
    accepted = int(profile.get("accepted_run_count") or 0)
    needs_review = int(profile.get("needs_review_run_count") or 0)
    rejected = int(profile.get("rejected_run_count") or 0)
    repair_attempts = int(profile.get("total_repair_attempt_count") or 0)
    prompt_version = _optional_str(profile.get("prompt_version")) or ""
    return (pass_rate_value, accepted, -needs_review, -rejected, -repair_attempts, prompt_version)


def _prompt_model_rollback_trigger_reasons(profile: dict[str, object]) -> list[str]:
    reasons: list[str] = []
    run_count = int(profile.get("run_count") or 0)
    if run_count <= 0:
        return ["no_attributed_runs"]
    pass_rate = profile.get("benchmark_pass_rate")
    if isinstance(pass_rate, (int, float)) and pass_rate < 0.5:
        reasons.append("benchmark_pass_rate_below_threshold")
    needs_review = int(profile.get("needs_review_run_count") or 0)
    rejected = int(profile.get("rejected_run_count") or 0)
    failure_rate = (needs_review + rejected) / run_count
    if failure_rate >= 0.5:
        reasons.append("acceptance_failure_rate_high")
    if int(profile.get("total_repair_attempt_count") or 0) >= 2:
        reasons.append("repair_attempt_pressure_high")
    if int(profile.get("provider_call_skipped_count") or 0) > 0 and int(profile.get("cache_hit_count") or 0) > 0:
        reasons.append("cached_provider_skip_observed")
    return reasons


def _serialize_prompt_model_rollback_advisory_item(
    *,
    profile: dict[str, object],
    baseline_profile: dict[str, object] | None,
    trigger_reasons: list[str],
) -> dict[str, object]:
    rollback_target = None
    recommended_action = "manual_review"
    if baseline_profile is not None:
        rollback_target = {
            "prompt_version": baseline_profile.get("prompt_version"),
            "benchmark_pass_rate": baseline_profile.get("benchmark_pass_rate"),
            "accepted_run_count": baseline_profile.get("accepted_run_count"),
            "needs_review_run_count": baseline_profile.get("needs_review_run_count"),
            "rejected_run_count": baseline_profile.get("rejected_run_count"),
            "total_repair_attempt_count": baseline_profile.get("total_repair_attempt_count"),
        }
        recommended_action = "review_rollback_to_observed_baseline"
    elif "no_attributed_runs" in trigger_reasons:
        recommended_action = "collect_evaluation_evidence"
    priority_score = 0
    priority_score += 40 if "benchmark_pass_rate_below_threshold" in trigger_reasons else 0
    priority_score += 30 if "acceptance_failure_rate_high" in trigger_reasons else 0
    priority_score += 20 if "repair_attempt_pressure_high" in trigger_reasons else 0
    priority_score += 10 if "cached_provider_skip_observed" in trigger_reasons else 0
    return {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-item-v1",
        "prompt_key": profile.get("prompt_key"),
        "prompt_version": profile.get("prompt_version"),
        "prompt_schema_name": profile.get("prompt_schema_name"),
        "model": profile.get("model"),
        "run_count": profile.get("run_count"),
        "ai_call_count": profile.get("ai_call_count"),
        "accepted_run_count": profile.get("accepted_run_count"),
        "needs_review_run_count": profile.get("needs_review_run_count"),
        "rejected_run_count": profile.get("rejected_run_count"),
        "benchmark_pass_rate": profile.get("benchmark_pass_rate"),
        "benchmark_score_run_count": profile.get("benchmark_score_run_count"),
        "total_repair_attempt_count": profile.get("total_repair_attempt_count"),
        "trigger_reasons": trigger_reasons,
        "recommended_action": recommended_action,
        "rollback_target": rollback_target,
        "rollback_priority_score": priority_score,
        "rollout_decision_written": False,
    }


def _record_prompt_model_rollout_decision(
    db: Session,
    *,
    prompt_key: str,
    prompt_version: str,
    prompt_schema_name: str,
    model: str,
    decision: str,
    provider: str | None = None,
    decision_status: str = "recorded",
    target_prompt_version: str | None = None,
    evidence_source: str = "operator_review",
    evidence_window_run_count: int = 0,
    benchmark_pass_rate: float | None = None,
    accepted_run_count: int = 0,
    needs_review_run_count: int = 0,
    rejected_run_count: int = 0,
    total_repair_attempt_count: int = 0,
    decision_reason: str | None = None,
    decided_by: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    prompt_key_value = _required_compact_text(prompt_key, field_name="prompt_key", max_length=160)
    prompt_version_value = _required_compact_text(prompt_version, field_name="prompt_version", max_length=64)
    prompt_schema_name_value = _required_compact_text(
        prompt_schema_name,
        field_name="prompt_schema_name",
        max_length=160,
    )
    model_value = _required_compact_text(model, field_name="model", max_length=120)
    provider_value = _optional_compact_text(provider, max_length=64)
    provider_value = provider_value.lower() if provider_value is not None else None
    decision_value = _required_prompt_model_rollout_token(decision, field_name="decision")
    decision_status_value = _required_prompt_model_rollout_token(
        decision_status,
        field_name="decision_status",
    )
    target_prompt_version_value = _optional_compact_text(target_prompt_version, max_length=64)
    evidence_source_value = _required_compact_text(
        evidence_source,
        field_name="evidence_source",
        max_length=120,
    )
    decision_reason_value = _optional_prompt_model_rollout_reason(decision_reason)
    source_value = _optional_compact_text(source, max_length=120)
    decided_by_hash_prefix = _optional_identity_hash_prefix(decided_by)
    evidence_window_count = _required_non_negative_int(
        evidence_window_run_count,
        field_name="evidence_window_run_count",
    )
    accepted_count = _required_non_negative_int(accepted_run_count, field_name="accepted_run_count")
    needs_review_count = _required_non_negative_int(
        needs_review_run_count,
        field_name="needs_review_run_count",
    )
    rejected_count = _required_non_negative_int(rejected_run_count, field_name="rejected_run_count")
    repair_attempt_count = _required_non_negative_int(
        total_repair_attempt_count,
        field_name="total_repair_attempt_count",
    )
    benchmark_pass_rate_value = _optional_ratio_value(benchmark_pass_rate, field_name="benchmark_pass_rate")
    if decision_value == "rollback" and target_prompt_version_value is None:
        raise ValueError("target_prompt_version is required for rollback decisions")
    decision_key = _prompt_model_rollout_decision_key(
        prompt_key=prompt_key_value,
        prompt_version=prompt_version_value,
        prompt_schema_name=prompt_schema_name_value,
        model=model_value,
        provider=provider_value,
        decision=decision_value,
        decision_status=decision_status_value,
        target_prompt_version=target_prompt_version_value,
        evidence_source=evidence_source_value,
        evidence_window_run_count=evidence_window_count,
        benchmark_pass_rate=benchmark_pass_rate_value,
        accepted_run_count=accepted_count,
        needs_review_run_count=needs_review_count,
        rejected_run_count=rejected_count,
        total_repair_attempt_count=repair_attempt_count,
        decision_reason=decision_reason_value,
        decided_by_hash_prefix=decided_by_hash_prefix,
        source=source_value,
    )
    existing = (
        db.query(GeneratedPromptModelRolloutDecision)
        .filter(GeneratedPromptModelRolloutDecision.decision_key == decision_key)
        .first()
    )
    if existing is not None:
        return {
            "profile": PROMPT_MODEL_ROLLOUT_DECISION_RECORD_PROFILE,
            "record_status": "existing",
            "decision": _serialize_prompt_model_rollout_decision(existing),
            "rollout_config_changed": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "request_input_returned": False,
            "raw_urls_returned": False,
            "raw_html_returned": False,
            "api_key_returned": False,
        }
    row = GeneratedPromptModelRolloutDecision(
        decision_key=decision_key,
        prompt_key=prompt_key_value,
        prompt_version=prompt_version_value,
        prompt_schema_name=prompt_schema_name_value,
        model=model_value,
        provider=provider_value,
        decision=decision_value,
        decision_status=decision_status_value,
        target_prompt_version=target_prompt_version_value,
        evidence_source=evidence_source_value,
        evidence_window_run_count=evidence_window_count,
        benchmark_pass_rate=benchmark_pass_rate_value,
        accepted_run_count=accepted_count,
        needs_review_run_count=needs_review_count,
        rejected_run_count=rejected_count,
        total_repair_attempt_count=repair_attempt_count,
        decision_reason=decision_reason_value,
        decided_by_hash_prefix=decided_by_hash_prefix,
        source=source_value,
        decision_json={
            "profile": "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-entry-v1",
            "evidence_source": evidence_source_value,
            "operator_recorded": True,
            "rollout_config_changed": False,
            "auto_rollback_executed": False,
            "decision_reason": decision_reason_value,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_url_returned": False,
            "raw_html_returned": False,
            "api_key_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": PROMPT_MODEL_ROLLOUT_DECISION_RECORD_PROFILE,
        "record_status": "inserted",
        "decision": _serialize_prompt_model_rollout_decision(row),
        "rollout_config_changed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
    }


def _prompt_model_rollout_decision_profile(
    db: Session,
    *,
    limit: int,
    prompt_key: str | None = None,
    model: str | None = None,
    decision_status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    prompt_key_value = _optional_compact_text(prompt_key, max_length=160)
    model_value = _optional_compact_text(model, max_length=120)
    decision_status_value = _optional_prompt_model_rollout_token(
        decision_status,
        field_name="decision_status",
    )
    query = db.query(GeneratedPromptModelRolloutDecision)
    if prompt_key_value is not None:
        query = query.filter(GeneratedPromptModelRolloutDecision.prompt_key == prompt_key_value)
    if model_value is not None:
        query = query.filter(GeneratedPromptModelRolloutDecision.model == model_value)
    if decision_status_value is not None:
        query = query.filter(
            GeneratedPromptModelRolloutDecision.decision_status == decision_status_value
        )
    rows = query.order_by(GeneratedPromptModelRolloutDecision.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    decision_counts: Counter[str] = Counter(str(getattr(row, "decision", "unknown") or "unknown") for row in rows)
    status_counts: Counter[str] = Counter(
        str(getattr(row, "decision_status", "unknown") or "unknown") for row in rows
    )
    return {
        "profile": PROMPT_MODEL_ROLLOUT_DECISION_PROFILE,
        "decision_source": "generated_prompt_model_rollout_decisions",
        "authoritative_rollout_decision_ledger": True,
        "prompt_key_filter": prompt_key_value,
        "model_filter": model_value,
        "decision_status_filter": decision_status_value,
        "decision_count": len(rows),
        "decision_limit": limit,
        "decision_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "decision_truncated": truncated,
        "decision_counts": dict(decision_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "decision_status_counts": dict(status_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "decisions": [_serialize_prompt_model_rollout_decision(row) for row in rows],
        "rollout_config_changed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_rollout_decision_sample",
            "compact_decision_metadata_only",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_offline_replay_executor",
            "not_auto_rollback",
            "not_training_job",
        ],
    }


def _required_prompt_model_rollout_token(value: object, *, field_name: str) -> str:
    token = _required_compact_text(value, field_name=field_name, max_length=32).lower()
    allowed = {"promote", "hold", "rollback", "reject", "shadow", "experiment"}
    if field_name == "decision_status":
        allowed = {"recorded", "approved", "rejected", "superseded", "expired"}
    if token not in allowed:
        allowed_text = ", ".join(sorted(allowed))
        raise ValueError(f"{field_name} must be one of {allowed_text}")
    return token


def _optional_prompt_model_rollout_token(value: object, *, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    return _required_prompt_model_rollout_token(value, field_name=field_name)


def _optional_prompt_model_rollout_reason(value: object) -> str | None:
    if value in (None, ""):
        return None
    reason = _required_compact_text(value, field_name="decision_reason", max_length=120).lower()
    return reason


def _required_non_negative_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


def _optional_ratio_value(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a number between 0 and 1")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0 or parsed > 1:
        raise ValueError(f"{field_name} must be a number between 0 and 1")
    return round(parsed, 4)


def _required_ratio_value(value: object, *, field_name: str) -> float:
    parsed = _optional_ratio_value(value, field_name=field_name)
    if parsed is None:
        raise ValueError(f"{field_name} must be a number between 0 and 1")
    return parsed


def _prompt_model_rollout_decision_key(
    *,
    prompt_key: str,
    prompt_version: str,
    prompt_schema_name: str,
    model: str,
    provider: str | None,
    decision: str,
    decision_status: str,
    target_prompt_version: str | None,
    evidence_source: str,
    evidence_window_run_count: int,
    benchmark_pass_rate: float | None,
    accepted_run_count: int,
    needs_review_run_count: int,
    rejected_run_count: int,
    total_repair_attempt_count: int,
    decision_reason: str | None,
    decided_by_hash_prefix: str | None,
    source: str | None,
) -> str:
    payload = {
        "prompt_key": prompt_key,
        "prompt_version": prompt_version,
        "prompt_schema_name": prompt_schema_name,
        "model": model,
        "provider": provider,
        "decision": decision,
        "decision_status": decision_status,
        "target_prompt_version": target_prompt_version,
        "evidence_source": evidence_source,
        "evidence_window_run_count": evidence_window_run_count,
        "benchmark_pass_rate": benchmark_pass_rate,
        "accepted_run_count": accepted_run_count,
        "needs_review_run_count": needs_review_run_count,
        "rejected_run_count": rejected_run_count,
        "total_repair_attempt_count": total_repair_attempt_count,
        "decision_reason": decision_reason,
        "decided_by_hash_prefix": decided_by_hash_prefix,
        "source": source,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"prompt-model-rollout-decision:{digest[:40]}"


def _serialize_prompt_model_rollout_decision(
    row: GeneratedPromptModelRolloutDecision,
) -> dict[str, object]:
    return {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-row-v1",
        "decision_key_hash_prefix": hashlib.sha256(row.decision_key.encode("utf-8")).hexdigest()[:16],
        "prompt_key": row.prompt_key,
        "prompt_version": row.prompt_version,
        "prompt_schema_name": row.prompt_schema_name,
        "model": row.model,
        "provider": row.provider,
        "decision": row.decision,
        "decision_status": row.decision_status,
        "target_prompt_version": row.target_prompt_version,
        "evidence_source": row.evidence_source,
        "evidence_window_run_count": row.evidence_window_run_count,
        "benchmark_pass_rate": row.benchmark_pass_rate,
        "accepted_run_count": row.accepted_run_count,
        "needs_review_run_count": row.needs_review_run_count,
        "rejected_run_count": row.rejected_run_count,
        "total_repair_attempt_count": row.total_repair_attempt_count,
        "decision_reason": row.decision_reason,
        "decided_by_hash_prefix": row.decided_by_hash_prefix,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "rollout_config_changed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_rollout_decision_only",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_offline_replay_executor",
            "not_auto_rollback",
        ],
    }


def _enqueue_prompt_model_offline_replay_work_items(
    db: Session,
    rows: list[GeneratedScriptRun],
    run_summaries: list[dict[str, object]],
    *,
    commit: bool = True,
) -> dict[str, object]:
    advisory = _prompt_model_rollback_advisory_preview(rows)
    sample_manifest = _generated_learning_sample_manifest_profile(run_summaries)
    split_counts = sample_manifest.get("split_counts")
    if not isinstance(split_counts, dict):
        split_counts = {}
    holdout_sample_count = _non_negative_int(split_counts.get("holdout"))
    candidate_items = [
        item
        for item in advisory.get("advisory_items", [])
        if isinstance(item, dict)
    ]
    inserted_rows: list[GeneratedPromptModelOfflineReplayWorkItem] = []
    existing_count = 0
    skipped_count = 0
    for item in candidate_items:
        prompt_key = _optional_str(item.get("prompt_key"))
        prompt_version = _optional_str(item.get("prompt_version"))
        prompt_schema_name = _optional_str(item.get("prompt_schema_name"))
        model = _optional_str(item.get("model"))
        if prompt_key is None or prompt_version is None or prompt_schema_name is None or model is None:
            skipped_count += 1
            continue
        trigger_reasons = _compact_prompt_model_trigger_reasons(item.get("trigger_reasons"))
        rollback_target = item.get("rollback_target")
        target_prompt_version = None
        if isinstance(rollback_target, dict):
            target_prompt_version = _optional_str(rollback_target.get("prompt_version"))
        priority_score = _non_negative_int(item.get("rollback_priority_score"))
        replay_kind = (
            "rollback_target_holdout_replay"
            if target_prompt_version is not None
            else "prompt_model_regression_replay"
        )
        work_item_key = _prompt_model_offline_replay_work_item_key(
            prompt_key=prompt_key,
            prompt_version=prompt_version,
            prompt_schema_name=prompt_schema_name,
            model=model,
            replay_kind=replay_kind,
            target_prompt_version=target_prompt_version,
            trigger_reasons=trigger_reasons,
        )
        existing = (
            db.query(GeneratedPromptModelOfflineReplayWorkItem)
            .filter(GeneratedPromptModelOfflineReplayWorkItem.work_item_key == work_item_key)
            .first()
        )
        if existing is not None:
            existing_count += 1
            continue
        row = GeneratedPromptModelOfflineReplayWorkItem(
            work_item_key=work_item_key,
            prompt_key=prompt_key,
            prompt_version=prompt_version,
            prompt_schema_name=prompt_schema_name,
            model=model,
            provider=None,
            replay_kind=replay_kind,
            replay_status="pending",
            priority_score=priority_score,
            target_prompt_version=target_prompt_version,
            evidence_source="prompt_model_rollback_advisory_preview",
            trigger_reason_count=len(trigger_reasons),
            holdout_sample_count=holdout_sample_count,
            candidate_run_count=_non_negative_int(item.get("run_count")),
            work_item_json={
                "profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-v1",
                "source_profile": advisory.get("profile"),
                "sample_manifest_profile": sample_manifest.get("profile"),
                "recommended_action": _optional_str(item.get("recommended_action")),
                "trigger_reasons": trigger_reasons,
                "benchmark_pass_rate": item.get("benchmark_pass_rate")
                if isinstance(item.get("benchmark_pass_rate"), (int, float))
                else None,
                "benchmark_score_run_count": _non_negative_int(item.get("benchmark_score_run_count")),
                "accepted_run_count": _non_negative_int(item.get("accepted_run_count")),
                "needs_review_run_count": _non_negative_int(item.get("needs_review_run_count")),
                "rejected_run_count": _non_negative_int(item.get("rejected_run_count")),
                "total_repair_attempt_count": _non_negative_int(item.get("total_repair_attempt_count")),
                "split_policy": "deterministic_sha256_mod_5_holdout",
                "payload_bytes_read": False,
                "offline_replay_executed": False,
                "request_input_returned": False,
                "prompt_text_returned": False,
                "completion_text_returned": False,
                "raw_url_returned": False,
                "raw_html_returned": False,
                "api_key_returned": False,
            },
        )
        db.add(row)
        inserted_rows.append(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_ENQUEUE_PROFILE,
        "source": "prompt_model_rollback_advisory_preview_and_learning_sample_manifest_profile",
        "candidate_advisory_item_count": len(candidate_items),
        "inserted_work_item_count": len(inserted_rows),
        "existing_work_item_count": existing_count,
        "skipped_work_item_count": skipped_count,
        "holdout_sample_count": holdout_sample_count,
        "work_item_profiles": [
            _serialize_prompt_model_offline_replay_work_item(row)
            for row in inserted_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "work_item_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "work_item_profile_count": min(len(inserted_rows), SCORECARD_PROFILE_ITEM_LIMIT),
        "work_item_profile_total_count": len(inserted_rows),
        "work_item_profile_truncated": len(inserted_rows) > SCORECARD_PROFILE_ITEM_LIMIT,
        "execution_policy": {
            "ledger_write": True,
            "offline_replay_executed": False,
            "payload_bytes_read": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
            "idempotency_key": "prompt_model_replay_scope_digest",
        },
        "limitations": [
            "offline_replay_work_item_enqueue_only",
            "compact_advisory_evidence_only",
            "not_offline_replay_executor",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_work_item_profile(
    db: Session,
    *,
    limit: int,
    replay_status: str | None = None,
    prompt_key: str | None = None,
    model: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    replay_status_value = _optional_compact_text(replay_status, max_length=32)
    prompt_key_value = _optional_compact_text(prompt_key, max_length=160)
    model_value = _optional_compact_text(model, max_length=120)
    query = db.query(GeneratedPromptModelOfflineReplayWorkItem)
    if replay_status_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayWorkItem.replay_status == replay_status_value.lower())
    if prompt_key_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayWorkItem.prompt_key == prompt_key_value)
    if model_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayWorkItem.model == model_value)
    rows = query.order_by(GeneratedPromptModelOfflineReplayWorkItem.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    observed_at = datetime.now(timezone.utc)
    status_counts: Counter[str] = Counter(str(getattr(row, "replay_status", "unknown") or "unknown") for row in rows)
    replay_kind_counts: Counter[str] = Counter(str(getattr(row, "replay_kind", "unknown") or "unknown") for row in rows)
    claimed_expired_count = sum(1 for row in rows if _prompt_model_offline_replay_claim_expired(row, observed_at))
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_PROFILE,
        "work_item_source": "generated_prompt_model_offline_replay_work_items",
        "authoritative_offline_replay_work_item_ledger": True,
        "replay_status_filter": replay_status_value.lower() if replay_status_value is not None else None,
        "prompt_key_filter": prompt_key_value,
        "model_filter": model_value,
        "work_item_count": len(rows),
        "pending_work_item_count": status_counts.get("pending", 0),
        "work_item_limit": limit,
        "work_item_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "work_item_truncated": truncated,
        "replay_status_counts": dict(status_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "replay_kind_counts": dict(replay_kind_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "claimed_expired_work_item_count": claimed_expired_count,
        "work_items": [_serialize_prompt_model_offline_replay_work_item(row) for row in rows],
        "offline_replay_executed": False,
        "payload_bytes_read": False,
        "prompt_config_changed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_offline_replay_work_item_sample",
            "compact_work_item_metadata_only",
            "not_offline_replay_executor",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
        ],
    }


def _claim_next_prompt_model_offline_replay_work_item(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    timeout_seconds = _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds)
    claim_now = now or datetime.now(timezone.utc)
    claim_expires_at = claim_now + timedelta(seconds=timeout_seconds)
    query = (
        db.query(GeneratedPromptModelOfflineReplayWorkItem)
        .filter(GeneratedPromptModelOfflineReplayWorkItem.replay_status == "pending")
        .order_by(
            GeneratedPromptModelOfflineReplayWorkItem.priority_score.desc(),
            GeneratedPromptModelOfflineReplayWorkItem.created_at.asc(),
            GeneratedPromptModelOfflineReplayWorkItem.id.asc(),
        )
        .limit(1)
    )
    with_for_update = getattr(query, "with_for_update", None)
    if callable(with_for_update):
        query = with_for_update()
    rows = query.all()
    row = rows[0] if rows else None
    if row is None:
        return _prompt_model_offline_replay_claim_next_response(
            row=None,
            claim_next_result="no_pending_work_item",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            claim_expires_at=claim_expires_at,
        )

    claim_token = secrets.token_urlsafe(32)
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    claim_token_hash_prefix = claim_token_hash[:16]
    attempt_count = (_int_summary_value(getattr(row, "attempt_count", None)) or 0) + 1
    row.replay_status = "claimed"
    row.worker_id = normalized_worker_id
    row.claim_token_hash = claim_token_hash
    row.claim_token_hash_prefix = claim_token_hash_prefix
    row.claimed_at = claim_now
    row.claim_expires_at = claim_expires_at
    row.last_heartbeat_at = None
    row.attempt_count = attempt_count
    existing_json = getattr(row, "work_item_json", None)
    if not isinstance(existing_json, dict):
        existing_json = {}
    row.work_item_json = {
        **existing_json,
        "claim_profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_CLAIM_NEXT_PROFILE,
        "worker_id": normalized_worker_id,
        "claimed_at": claim_now.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "visibility_timeout_seconds": timeout_seconds,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "attempt_count": attempt_count,
        "offline_replay_executed": False,
    }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _prompt_model_offline_replay_claim_next_response(
        row=row,
        claim_next_result="claimed",
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=timeout_seconds,
        claim_token=claim_token,
        claim_token_hash_prefix=claim_token_hash_prefix,
        claimed_at=claim_now,
        claim_expires_at=claim_expires_at,
    )


def _prompt_model_offline_replay_claim_next_response(
    *,
    row: GeneratedPromptModelOfflineReplayWorkItem | None,
    claim_next_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    claim_expires_at: datetime,
) -> dict[str, object]:
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_CLAIM_NEXT_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "claim_next_result": claim_next_result,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_prompt_model_offline_replay_work_item(row) if row is not None else None,
        "execution_policy": {
            "claim_only": True,
            "offline_replay_executed": False,
            "payload_bytes_read": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "claim_only",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "not_worker_heartbeat",
            "not_completion_protocol",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _heartbeat_prompt_model_offline_replay_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    worker_stage: str,
    progress_summary: dict[str, object] | None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    normalized_stage = _required_prompt_model_offline_replay_worker_stage(worker_stage)
    heartbeat_at = now or datetime.now(timezone.utc)
    row = _prompt_model_offline_replay_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _prompt_model_offline_replay_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=heartbeat_at,
    )
    compact_progress = _compact_prompt_model_offline_replay_progress_summary(progress_summary)
    if guard_result != "ok" or row is None:
        return _prompt_model_offline_replay_heartbeat_response(
            row=row,
            heartbeat_result=guard_result,
            worker_id=normalized_worker_id,
            worker_stage=normalized_stage,
            heartbeat_at=heartbeat_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
            progress_summary=compact_progress,
        )

    row.last_heartbeat_at = heartbeat_at
    existing_json = getattr(row, "work_item_json", None)
    if not isinstance(existing_json, dict):
        existing_json = {}
    row.work_item_json = {
        **existing_json,
        "heartbeat_profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_HEARTBEAT_PROFILE,
        "worker_id": normalized_worker_id,
        "worker_stage": normalized_stage,
        "last_heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": compact_progress,
    }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _prompt_model_offline_replay_heartbeat_response(
        row=row,
        heartbeat_result="recorded",
        worker_id=normalized_worker_id,
        worker_stage=normalized_stage,
        heartbeat_at=heartbeat_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
        progress_summary=compact_progress,
    )


def _complete_prompt_model_offline_replay_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    completion_status: str,
    completion_summary: dict[str, object] | None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    normalized_completion_status = _required_prompt_model_offline_replay_completion_status(completion_status)
    completed_at = now or datetime.now(timezone.utc)
    row = _prompt_model_offline_replay_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _prompt_model_offline_replay_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=completed_at,
    )
    compact_summary = _compact_prompt_model_offline_replay_progress_summary(completion_summary)
    if guard_result != "ok" or row is None:
        return _prompt_model_offline_replay_completion_response(
            row=row,
            completion_result=guard_result,
            worker_id=normalized_worker_id,
            completion_status=normalized_completion_status,
            completed_at=completed_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
            completion_summary=compact_summary,
        )

    row.replay_status = normalized_completion_status
    row.completed_at = completed_at
    row.worker_id = None
    row.claim_token_hash = None
    row.claim_token_hash_prefix = None
    row.claim_expires_at = None
    existing_json = getattr(row, "work_item_json", None)
    if not isinstance(existing_json, dict):
        existing_json = {}
    row.work_item_json = {
        **existing_json,
        "completion_profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_COMPLETION_PROFILE,
        "worker_id": normalized_worker_id,
        "completion_status": normalized_completion_status,
        "completed_at": completed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "completion_summary": compact_summary,
        "offline_replay_executed_by_endpoint": False,
    }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _prompt_model_offline_replay_completion_response(
        row=row,
        completion_result=normalized_completion_status,
        worker_id=normalized_worker_id,
        completion_status=normalized_completion_status,
        completed_at=completed_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
        completion_summary=compact_summary,
    )


def _reclaim_expired_prompt_model_offline_replay_work_items(
    db: Session,
    *,
    limit: int,
    max_attempt_count: int,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if isinstance(max_attempt_count, bool) or max_attempt_count < 1 or max_attempt_count > 100:
        raise ValueError("max_attempt_count must be between 1 and 100")
    observed_at = now or datetime.now(timezone.utc)
    query = (
        db.query(GeneratedPromptModelOfflineReplayWorkItem)
        .filter(GeneratedPromptModelOfflineReplayWorkItem.replay_status == "claimed")
        .order_by(
            GeneratedPromptModelOfflineReplayWorkItem.claim_expires_at.asc(),
            GeneratedPromptModelOfflineReplayWorkItem.priority_score.desc(),
            GeneratedPromptModelOfflineReplayWorkItem.id.asc(),
        )
        .limit(limit + 1)
    )
    with_for_update = getattr(query, "with_for_update", None)
    if callable(with_for_update):
        query = with_for_update()
    candidates = query.all()
    truncated = len(candidates) > limit
    candidates = candidates[:limit]
    reclaimed_rows: list[GeneratedPromptModelOfflineReplayWorkItem] = []
    failed_rows: list[GeneratedPromptModelOfflineReplayWorkItem] = []
    active_claim_count = 0
    for row in candidates:
        if not _prompt_model_offline_replay_claim_expired(row, observed_at):
            active_claim_count += 1
            continue
        claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        attempt_count = _int_summary_value(getattr(row, "attempt_count", None)) or 0
        existing_json = getattr(row, "work_item_json", None)
        if not isinstance(existing_json, dict):
            existing_json = {}
        if attempt_count >= max_attempt_count:
            row.replay_status = "failed"
            row.completed_at = observed_at
            failed_rows.append(row)
            reclaim_result = "failed_attempts_exhausted"
        else:
            row.replay_status = "pending"
            reclaimed_rows.append(row)
            reclaim_result = "reclaimed_to_pending"
        row.worker_id = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claim_expires_at = None
        row.work_item_json = {
            **existing_json,
            "reclaim_profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_RECLAIM_PROFILE,
            "reclaim_result": reclaim_result,
            "reclaimed_at": observed_at.isoformat(),
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "attempt_count": attempt_count,
            "max_attempt_count": max_attempt_count,
            "offline_replay_executed_by_endpoint": False,
        }
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_RECLAIM_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "observed_at": observed_at.isoformat(),
        "limit": limit,
        "max_attempt_count": max_attempt_count,
        "candidate_claimed_work_item_count": len(candidates) + (1 if truncated else 0),
        "candidate_truncated": truncated,
        "reclaimed_work_item_count": len(reclaimed_rows),
        "failed_work_item_count": len(failed_rows),
        "active_claim_count": active_claim_count,
        "reclaimed_work_items": [
            _serialize_prompt_model_offline_replay_work_item(row)
            for row in reclaimed_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "failed_work_items": [
            _serialize_prompt_model_offline_replay_work_item(row)
            for row in failed_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
        ],
        "execution_policy": {
            "reclaim_only": True,
            "offline_replay_executed": False,
            "payload_bytes_read": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "expired_claim_reclaim_only",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "claim_token_hash_only_returned_as_prefix",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_work_item_by_id(
    db: Session,
    work_item_id: int,
) -> GeneratedPromptModelOfflineReplayWorkItem | None:
    query = (
        db.query(GeneratedPromptModelOfflineReplayWorkItem)
        .filter(GeneratedPromptModelOfflineReplayWorkItem.id == int(work_item_id))
        .limit(1)
    )
    with_for_update = getattr(query, "with_for_update", None)
    if callable(with_for_update):
        query = with_for_update()
    rows = query.all()
    return rows[0] if rows else None


def _prompt_model_offline_replay_claim_guard(
    row: object | None,
    *,
    worker_id: str,
    claim_token: str,
    observed_at: datetime,
) -> tuple[str, str | None]:
    if row is None:
        return "not_found", None
    claim_token_hash_prefix = _optional_str(getattr(row, "claim_token_hash_prefix", None))
    if _optional_str(getattr(row, "replay_status", None)) != "claimed":
        return "not_claimed", claim_token_hash_prefix
    if _optional_str(getattr(row, "worker_id", None)) != worker_id:
        return "worker_mismatch", claim_token_hash_prefix
    if _prompt_model_offline_replay_claim_expired(row, observed_at):
        return "claim_expired", claim_token_hash_prefix
    expected_claim_token_hash = _optional_str(getattr(row, "claim_token_hash", None))
    submitted_claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    if expected_claim_token_hash is None or not secrets.compare_digest(
        submitted_claim_token_hash,
        expected_claim_token_hash,
    ):
        return "claim_token_mismatch", claim_token_hash_prefix
    return "ok", claim_token_hash_prefix or submitted_claim_token_hash[:16]


def _prompt_model_offline_replay_heartbeat_response(
    *,
    row: GeneratedPromptModelOfflineReplayWorkItem | None,
    heartbeat_result: str,
    worker_id: str,
    worker_stage: str,
    heartbeat_at: datetime,
    claim_token_hash_prefix: str | None,
    progress_summary: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_HEARTBEAT_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "heartbeat_result": heartbeat_result,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "worker_stage": worker_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": progress_summary,
        "work_item": _serialize_prompt_model_offline_replay_work_item(row) if row is not None else None,
        "execution_policy": {
            "heartbeat_only": True,
            "offline_replay_executed": False,
            "payload_bytes_read": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "heartbeat_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_progress_only",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_completion_response(
    *,
    row: GeneratedPromptModelOfflineReplayWorkItem | None,
    completion_result: str,
    worker_id: str,
    completion_status: str,
    completed_at: datetime,
    claim_token_hash_prefix: str | None,
    completion_summary: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_COMPLETION_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "completion_result": completion_result,
        "completion_status": completion_status,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id": worker_id,
        "completed_at": completed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "completion_summary": completion_summary,
        "work_item": _serialize_prompt_model_offline_replay_work_item(row) if row is not None else None,
        "execution_policy": {
            "completion_record_only": True,
            "offline_replay_executed_by_endpoint": False,
            "payload_bytes_read": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "completion_record_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_completion_summary_only",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _record_prompt_model_offline_replay_result(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    result_status: str,
    replayed_sample_count: int,
    passed_sample_count: int,
    failed_sample_count: int,
    error_count: int,
    evidence_source: str,
    artifact_digest_prefix: str | None,
    result_summary: dict[str, object] | None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    normalized_result_status = _required_prompt_model_offline_replay_result_status(result_status)
    normalized_evidence_source = _optional_compact_text(evidence_source, max_length=120) or "offline_replay_worker"
    compact_artifact_digest_prefix = _optional_artifact_digest_prefix(artifact_digest_prefix)
    replayed_count = _bounded_non_negative_count(replayed_sample_count, field_name="replayed_sample_count")
    passed_count = _bounded_non_negative_count(passed_sample_count, field_name="passed_sample_count")
    failed_count = _bounded_non_negative_count(failed_sample_count, field_name="failed_sample_count")
    error_count_value = _bounded_non_negative_count(error_count, field_name="error_count")
    recorded_at = now or datetime.now(timezone.utc)
    row = _prompt_model_offline_replay_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _prompt_model_offline_replay_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=recorded_at,
    )
    compact_summary = _compact_prompt_model_offline_replay_progress_summary(result_summary)
    if guard_result != "ok" or row is None:
        return _prompt_model_offline_replay_result_record_response(
            result_row=None,
            work_item=row,
            record_result=guard_result,
            worker_id=normalized_worker_id,
            recorded_at=recorded_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )
    score_pass_rate = passed_count / replayed_count if replayed_count > 0 else None
    result_key = _prompt_model_offline_replay_result_key(
        work_item_id=work_item_id,
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_status=normalized_result_status,
        replayed_sample_count=replayed_count,
        passed_sample_count=passed_count,
        failed_sample_count=failed_count,
        error_count=error_count_value,
    )
    existing = (
        db.query(GeneratedPromptModelOfflineReplayResult)
        .filter(GeneratedPromptModelOfflineReplayResult.result_key == result_key)
        .first()
    )
    if existing is not None:
        return _prompt_model_offline_replay_result_record_response(
            result_row=existing,
            work_item=row,
            record_result="existing_result",
            worker_id=normalized_worker_id,
            recorded_at=recorded_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )
    work_item_key = _optional_str(getattr(row, "work_item_key", None))
    result_row = GeneratedPromptModelOfflineReplayResult(
        result_key=result_key,
        work_item_id=_int_summary_value(getattr(row, "id", None)),
        work_item_key_hash_prefix=hashlib.sha256(work_item_key.encode("utf-8")).hexdigest()[:16]
        if work_item_key is not None
        else None,
        prompt_key=_optional_str(getattr(row, "prompt_key", None)) or "unknown",
        prompt_version=_optional_str(getattr(row, "prompt_version", None)) or "unknown",
        prompt_schema_name=_optional_str(getattr(row, "prompt_schema_name", None)) or "unknown",
        model=_optional_str(getattr(row, "model", None)) or "unknown",
        provider=_optional_str(getattr(row, "provider", None)),
        replay_kind=_optional_str(getattr(row, "replay_kind", None)) or "unknown",
        result_status=normalized_result_status,
        replayed_sample_count=replayed_count,
        passed_sample_count=passed_count,
        failed_sample_count=failed_count,
        error_count=error_count_value,
        score_pass_rate=score_pass_rate,
        evidence_source=normalized_evidence_source,
        artifact_digest_prefix=compact_artifact_digest_prefix,
        worker_id_hash_prefix=hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16],
        claim_token_hash_prefix=claim_token_hash_prefix,
        result_json={
            "profile": PROMPT_MODEL_OFFLINE_REPLAY_RESULT_RECORD_PROFILE,
            "result_summary": compact_summary,
            "offline_replay_executed_by_endpoint": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "request_input_returned": False,
            "raw_url_returned": False,
            "raw_html_returned": False,
        },
    )
    db.add(result_row)
    commit = getattr(db, "commit", None)
    if callable(commit):
        commit()
    return _prompt_model_offline_replay_result_record_response(
        result_row=result_row,
        work_item=row,
        record_result="recorded",
        worker_id=normalized_worker_id,
        recorded_at=recorded_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
    )


def _process_claimed_prompt_model_offline_replay_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    complete: bool,
    min_pass_rate: float,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_worker_id(worker_id)
    normalized_claim_token = _required_claim_token(claim_token)
    if isinstance(min_pass_rate, bool) or not isinstance(min_pass_rate, (int, float)):
        raise ValueError("min_pass_rate must be a number between 0 and 1")
    min_pass_rate_value = float(min_pass_rate)
    if min_pass_rate_value < 0 or min_pass_rate_value > 1:
        raise ValueError("min_pass_rate must be a number between 0 and 1")
    observed_at = now or datetime.now(timezone.utc)
    row = _prompt_model_offline_replay_work_item_by_id(db, work_item_id)
    guard_result, claim_token_hash_prefix = _prompt_model_offline_replay_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        observed_at=observed_at,
    )
    if guard_result != "ok" or row is None:
        return _prompt_model_offline_replay_process_claimed_response(
            row=row,
            process_result=guard_result,
            worker_id=normalized_worker_id,
            processed_at=observed_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
            replay_counts={},
            result_record=None,
            completion_record=None,
            complete=complete,
        )

    work_item_json = getattr(row, "work_item_json", None)
    if not isinstance(work_item_json, dict):
        work_item_json = {}
    replayed_count = _int_summary_value(getattr(row, "holdout_sample_count", None)) or 0
    if replayed_count <= 0:
        replayed_count = _int_summary_value(getattr(row, "candidate_run_count", None)) or 0
    replayed_count = max(0, min(replayed_count, 1_000_000))
    observed_pass_rate = work_item_json.get("benchmark_pass_rate")
    if not isinstance(observed_pass_rate, (int, float)) or isinstance(observed_pass_rate, bool):
        accepted = _int_summary_value(work_item_json.get("accepted_run_count")) or 0
        needs_review = _int_summary_value(work_item_json.get("needs_review_run_count")) or 0
        rejected = _int_summary_value(work_item_json.get("rejected_run_count")) or 0
        observed_total = accepted + needs_review + rejected
        observed_pass_rate = accepted / observed_total if observed_total > 0 else None
    pass_rate = float(observed_pass_rate) if isinstance(observed_pass_rate, (int, float)) else None
    if pass_rate is not None:
        pass_rate = max(0.0, min(pass_rate, 1.0))
    if replayed_count <= 0:
        passed_count = 0
        failed_count = 0
        error_count = 1
        result_status = "error"
        process_result = "metadata_replay_no_samples"
    else:
        passed_count = int(round(replayed_count * (pass_rate if pass_rate is not None else 0.0)))
        passed_count = max(0, min(passed_count, replayed_count))
        failed_count = replayed_count - passed_count
        error_count = 0 if pass_rate is not None else 1
        if error_count:
            result_status = "error"
            process_result = "metadata_replay_missing_score"
        elif pass_rate >= min_pass_rate_value:
            result_status = "passed"
            process_result = "metadata_replay_passed"
        elif passed_count > 0:
            result_status = "partial"
            process_result = "metadata_replay_partial"
        else:
            result_status = "failed"
            process_result = "metadata_replay_failed"
    replay_counts = {
        "replayed_sample_count": replayed_count,
        "passed_sample_count": passed_count,
        "failed_sample_count": failed_count,
        "error_count": error_count,
        "score_pass_rate": round(pass_rate, 4) if pass_rate is not None else None,
        "min_pass_rate": min_pass_rate_value,
        "result_status": result_status,
    }
    result_summary = {
        "replay_candidate_count": _int_summary_value(getattr(row, "candidate_run_count", None)) or 0,
        "holdout_sample_count": _int_summary_value(getattr(row, "holdout_sample_count", None)) or 0,
        "completed_sample_count": replayed_count,
        "score_pass_count": passed_count,
        "score_fail_count": failed_count,
        "error_kind": "none" if error_count == 0 else process_result,
        "result_kind": "compact_metadata_replay",
    }
    artifact_digest_payload = {
        "work_item_id": work_item_id,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "replay_counts": replay_counts,
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_PROCESS_CLAIMED_PROFILE,
    }
    artifact_digest_prefix = hashlib.sha256(
        json.dumps(artifact_digest_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    result_record = _record_prompt_model_offline_replay_result(
        db,
        work_item_id=work_item_id,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        result_status=result_status,
        replayed_sample_count=replayed_count,
        passed_sample_count=passed_count,
        failed_sample_count=failed_count,
        error_count=error_count,
        evidence_source="compact_metadata_offline_replay_processor",
        artifact_digest_prefix=artifact_digest_prefix,
        result_summary=result_summary,
        now=observed_at,
    )
    completion_record = None
    if complete and result_record.get("record_result") in {"recorded", "existing_result"}:
        completion_record = _complete_prompt_model_offline_replay_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            completion_status="completed" if result_status in {"passed", "partial", "failed"} else "failed",
            completion_summary=result_summary,
            now=observed_at,
        )
    return _prompt_model_offline_replay_process_claimed_response(
        row=row,
        process_result=process_result,
        worker_id=normalized_worker_id,
        processed_at=observed_at,
        claim_token_hash_prefix=claim_token_hash_prefix,
        replay_counts=replay_counts,
        result_record=result_record,
        completion_record=completion_record,
        complete=complete,
    )


def _prompt_model_offline_replay_worker_tick(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int,
    complete: bool,
    min_pass_rate: float,
    now: datetime | None = None,
) -> dict[str, object]:
    tick_at = now or datetime.now(timezone.utc)
    normalized_worker_id = _required_worker_id(worker_id)
    claim_result = _claim_next_prompt_model_offline_replay_work_item(
        db,
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=visibility_timeout_seconds,
        now=tick_at,
    )
    sanitized_claim_result = _strip_prompt_model_offline_replay_raw_claim_tokens(claim_result)
    process_result: dict[str, object] | None = None
    worker_tick_result = "no_pending_work_item"
    if claim_result.get("claim_next_result") == "claimed":
        claim_token = _optional_str(claim_result.get("claim_token"))
        work_item_id = _int_summary_value(claim_result.get("work_item_id"))
        if claim_token is not None and work_item_id is not None:
            process_result = _process_claimed_prompt_model_offline_replay_work_item(
                db,
                work_item_id=work_item_id,
                worker_id=normalized_worker_id,
                claim_token=claim_token,
                complete=complete,
                min_pass_rate=min_pass_rate,
                now=tick_at,
            )
            worker_tick_result = _optional_str(process_result.get("process_result")) or "processed"
        else:
            worker_tick_result = "claimed_without_processable_token"
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORKER_TICK_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "worker_tick_result": worker_tick_result,
        "worker_id_hash_prefix": hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16],
        "tick_at": tick_at.isoformat(),
        "visibility_timeout_seconds": _bounded_generated_crawler_claim_timeout(visibility_timeout_seconds),
        "complete_requested": complete,
        "min_pass_rate": min_pass_rate,
        "claim_result": sanitized_claim_result,
        "process_result": process_result,
        "claim_token_returned": False,
        "execution_policy": {
            "single_synchronous_tick": True,
            "claim_next_called": True,
            "process_claimed_called": process_result is not None,
            "raw_claim_token_returned": False,
            "offline_replay_executed_by_endpoint": False,
            "generated_script_executed": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "single_synchronous_worker_tick",
            "compact_metadata_replay_processor",
            "claim_token_not_returned",
            "not_worker_daemon",
            "not_background_heartbeat_loop",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_result_profile(
    db: Session,
    *,
    limit: int,
    result_status: str | None = None,
    prompt_key: str | None = None,
    model: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    result_status_value = _optional_compact_text(result_status, max_length=32)
    prompt_key_value = _optional_compact_text(prompt_key, max_length=160)
    model_value = _optional_compact_text(model, max_length=120)
    query = db.query(GeneratedPromptModelOfflineReplayResult)
    if result_status_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayResult.result_status == result_status_value.lower())
    if prompt_key_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayResult.prompt_key == prompt_key_value)
    if model_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayResult.model == model_value)
    rows = query.order_by(GeneratedPromptModelOfflineReplayResult.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: Counter[str] = Counter(str(getattr(row, "result_status", "unknown") or "unknown") for row in rows)
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_RESULT_PROFILE,
        "source": "generated_prompt_model_offline_replay_results",
        "authoritative_offline_replay_result_ledger": True,
        "result_status_filter": result_status_value.lower() if result_status_value is not None else None,
        "prompt_key_filter": prompt_key_value,
        "model_filter": model_value,
        "result_count": len(rows),
        "result_limit": limit,
        "result_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "result_truncated": truncated,
        "result_status_counts": dict(status_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "results": [_serialize_prompt_model_offline_replay_result(row) for row in rows],
        "offline_replay_executed_by_endpoint": False,
        "payload_bytes_read_by_endpoint": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_offline_replay_result_sample",
            "compact_result_metadata_only",
            "not_offline_replay_executor",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
        ],
    }


def _prompt_model_offline_replay_rollout_gate_profile(
    db: Session,
    *,
    limit: int,
    prompt_key: str | None = None,
    model: str | None = None,
    min_result_count: int,
    min_replayed_sample_count: int,
    min_pass_rate: float,
    max_error_rate: float,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    min_result_count_value = _bounded_non_negative_count(min_result_count, field_name="min_result_count")
    if min_result_count_value < 1:
        raise ValueError("min_result_count must be at least 1")
    min_replayed_sample_count_value = _bounded_non_negative_count(
        min_replayed_sample_count,
        field_name="min_replayed_sample_count",
    )
    if min_replayed_sample_count_value < 1:
        raise ValueError("min_replayed_sample_count must be at least 1")
    min_pass_rate_value = _required_ratio_value(min_pass_rate, field_name="min_pass_rate")
    max_error_rate_value = _required_ratio_value(max_error_rate, field_name="max_error_rate")
    prompt_key_value = _optional_compact_text(prompt_key, max_length=160)
    model_value = _optional_compact_text(model, max_length=120)
    query = db.query(GeneratedPromptModelOfflineReplayResult)
    if prompt_key_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayResult.prompt_key == prompt_key_value)
    if model_value is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayResult.model == model_value)
    rows = query.order_by(GeneratedPromptModelOfflineReplayResult.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    grouped: dict[tuple[str, str, str, str], dict[str, object]] = {}
    for row in rows:
        key = (
            _optional_str(getattr(row, "prompt_key", None)) or "unknown",
            _optional_str(getattr(row, "prompt_version", None)) or "unknown",
            _optional_str(getattr(row, "prompt_schema_name", None)) or "unknown",
            _optional_str(getattr(row, "model", None)) or "unknown",
        )
        profile = grouped.setdefault(
            key,
            {
                "prompt_key": key[0],
                "prompt_version": key[1],
                "prompt_schema_name": key[2],
                "model": key[3],
                "result_count": 0,
                "replayed_sample_count": 0,
                "passed_sample_count": 0,
                "failed_sample_count": 0,
                "error_count": 0,
                "result_status_counts": Counter(),
                "latest_result_created_at": None,
            },
        )
        profile["result_count"] = int(profile["result_count"]) + 1
        profile["replayed_sample_count"] = int(profile["replayed_sample_count"]) + (
            _int_summary_value(getattr(row, "replayed_sample_count", None)) or 0
        )
        profile["passed_sample_count"] = int(profile["passed_sample_count"]) + (
            _int_summary_value(getattr(row, "passed_sample_count", None)) or 0
        )
        profile["failed_sample_count"] = int(profile["failed_sample_count"]) + (
            _int_summary_value(getattr(row, "failed_sample_count", None)) or 0
        )
        profile["error_count"] = int(profile["error_count"]) + (
            _int_summary_value(getattr(row, "error_count", None)) or 0
        )
        status_counts = profile["result_status_counts"]
        if isinstance(status_counts, Counter):
            status_counts[_optional_str(getattr(row, "result_status", None)) or "unknown"] += 1
        created_at = getattr(row, "created_at", None)
        if isinstance(created_at, datetime):
            latest = profile.get("latest_result_created_at")
            if not isinstance(latest, datetime) or created_at > latest:
                profile["latest_result_created_at"] = created_at
    gate_profiles = [
        _prompt_model_offline_replay_rollout_gate_item(
            profile,
            min_result_count=min_result_count_value,
            min_replayed_sample_count=min_replayed_sample_count_value,
            min_pass_rate=min_pass_rate_value,
            max_error_rate=max_error_rate_value,
        )
        for profile in grouped.values()
    ]
    gate_profiles.sort(
        key=lambda item: (
            item["rollout_gate_decision"] != "eligible_for_rollout_review",
            -float(item.get("pass_rate") or 0),
            -int(item.get("replayed_sample_count") or 0),
        )
    )
    decision_counts: Counter[str] = Counter(str(item["rollout_gate_decision"]) for item in gate_profiles)
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_ROLLOUT_GATE_PROFILE,
        "source": "generated_prompt_model_offline_replay_results",
        "authoritative_offline_replay_result_ledger": True,
        "prompt_key_filter": prompt_key_value,
        "model_filter": model_value,
        "result_limit": limit,
        "result_count": len(rows),
        "result_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "result_truncated": truncated,
        "gate_profile_count": len(gate_profiles),
        "rollout_gate_decision_counts": dict(decision_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "gate_thresholds": {
            "min_result_count": min_result_count_value,
            "min_replayed_sample_count": min_replayed_sample_count_value,
            "min_pass_rate": min_pass_rate_value,
            "max_error_rate": max_error_rate_value,
        },
        "gate_profiles": gate_profiles[:SCORECARD_PROFILE_ITEM_LIMIT],
        "rollout_config_changed": False,
        "rollout_decision_written": False,
        "offline_replay_executed_by_endpoint": False,
        "payload_bytes_read_by_endpoint": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "read_only_rollout_gate_profile",
            "bounded_offline_replay_result_sample",
            "compact_result_metadata_only",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_offline_replay_executor",
            "not_auto_rollback",
            "not_training_job",
        ],
    }


def _prompt_model_offline_replay_rollout_gate_item(
    profile: dict[str, object],
    *,
    min_result_count: int,
    min_replayed_sample_count: int,
    min_pass_rate: float,
    max_error_rate: float,
) -> dict[str, object]:
    result_count = int(profile.get("result_count") or 0)
    replayed_sample_count = int(profile.get("replayed_sample_count") or 0)
    passed_sample_count = int(profile.get("passed_sample_count") or 0)
    failed_sample_count = int(profile.get("failed_sample_count") or 0)
    error_count = int(profile.get("error_count") or 0)
    pass_rate = passed_sample_count / replayed_sample_count if replayed_sample_count > 0 else None
    error_rate = error_count / replayed_sample_count if replayed_sample_count > 0 else None
    blockers: list[str] = []
    if result_count < min_result_count:
        blockers.append("insufficient_result_count")
    if replayed_sample_count < min_replayed_sample_count:
        blockers.append("insufficient_replayed_sample_count")
    if pass_rate is None or pass_rate < min_pass_rate:
        blockers.append("pass_rate_below_threshold")
    if error_rate is not None and error_rate > max_error_rate:
        blockers.append("error_rate_above_threshold")
    decision = "eligible_for_rollout_review" if not blockers else "blocked_by_offline_replay_results"
    status_counts = profile.get("result_status_counts")
    latest_result_created_at = profile.get("latest_result_created_at")
    return {
        "prompt_key": profile.get("prompt_key"),
        "prompt_version": profile.get("prompt_version"),
        "prompt_schema_name": profile.get("prompt_schema_name"),
        "model": profile.get("model"),
        "rollout_gate_decision": decision,
        "blockers": blockers,
        "result_count": result_count,
        "replayed_sample_count": replayed_sample_count,
        "passed_sample_count": passed_sample_count,
        "failed_sample_count": failed_sample_count,
        "error_count": error_count,
        "pass_rate": round(pass_rate, 4) if pass_rate is not None else None,
        "error_rate": round(error_rate, 4) if error_rate is not None else None,
        "result_status_counts": dict(status_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT))
        if isinstance(status_counts, Counter)
        else {},
        "latest_result_created_at": latest_result_created_at.isoformat()
        if isinstance(latest_result_created_at, datetime)
        else None,
        "recommended_next_action": (
            "review_rollout_decision"
            if decision == "eligible_for_rollout_review"
            else "collect_more_or_improve_offline_replay_results"
        ),
        "rollout_config_changed": False,
        "rollout_decision_written": False,
    }


def _prompt_model_offline_replay_rollout_decision_controller(
    db: Session,
    *,
    prompt_key: str,
    prompt_version: str,
    prompt_schema_name: str,
    model: str,
    apply: bool,
    decision: str,
    decided_by: str | None,
    limit: int,
    min_result_count: int,
    min_replayed_sample_count: int,
    min_pass_rate: float,
    max_error_rate: float,
) -> dict[str, object]:
    prompt_key_value = _required_compact_text(prompt_key, field_name="prompt_key", max_length=160)
    prompt_version_value = _required_compact_text(prompt_version, field_name="prompt_version", max_length=64)
    prompt_schema_name_value = _required_compact_text(
        prompt_schema_name,
        field_name="prompt_schema_name",
        max_length=160,
    )
    model_value = _required_compact_text(model, field_name="model", max_length=120)
    decision_value = _required_prompt_model_rollout_token(decision, field_name="decision")
    if decision_value == "rollback":
        raise ValueError("offline replay rollout decision controller does not write rollback decisions")
    gate = _prompt_model_offline_replay_rollout_gate_profile(
        db,
        limit=limit,
        prompt_key=prompt_key_value,
        model=model_value,
        min_result_count=min_result_count,
        min_replayed_sample_count=min_replayed_sample_count,
        min_pass_rate=min_pass_rate,
        max_error_rate=max_error_rate,
    )
    gate_profiles = gate.get("gate_profiles")
    selected_gate = None
    if isinstance(gate_profiles, list):
        for item in gate_profiles:
            if not isinstance(item, dict):
                continue
            if (
                item.get("prompt_key") == prompt_key_value
                and item.get("prompt_version") == prompt_version_value
                and item.get("prompt_schema_name") == prompt_schema_name_value
                and item.get("model") == model_value
            ):
                selected_gate = item
                break
    controller_decision = "rollout_decision_recommended"
    blockers: list[str] = []
    if selected_gate is None:
        controller_decision = "blocked_by_missing_offline_replay_gate"
        blockers = ["missing_offline_replay_gate_profile"]
    else:
        gate_decision = _optional_str(selected_gate.get("rollout_gate_decision"))
        blockers_value = selected_gate.get("blockers")
        blockers = [str(item) for item in blockers_value] if isinstance(blockers_value, list) else []
        if gate_decision != "eligible_for_rollout_review":
            controller_decision = "blocked_by_offline_replay_results"
    record_result: dict[str, object] | None = None
    if apply and controller_decision == "rollout_decision_recommended":
        record_result = _record_prompt_model_rollout_decision(
            db,
            prompt_key=prompt_key_value,
            prompt_version=prompt_version_value,
            prompt_schema_name=prompt_schema_name_value,
            model=model_value,
            decision=decision_value,
            decision_status="approved",
            evidence_source="offline_replay_rollout_gate",
            evidence_window_run_count=_int_summary_value(selected_gate.get("result_count")) if selected_gate else 0,
            benchmark_pass_rate=float(selected_gate.get("pass_rate")) if selected_gate and isinstance(selected_gate.get("pass_rate"), (int, float)) else None,
            accepted_run_count=_int_summary_value(selected_gate.get("passed_sample_count")) if selected_gate else 0,
            needs_review_run_count=0,
            rejected_run_count=_int_summary_value(selected_gate.get("failed_sample_count")) if selected_gate else 0,
            total_repair_attempt_count=_int_summary_value(selected_gate.get("error_count")) if selected_gate else 0,
            decision_reason="offline_replay_gate_passed",
            decided_by=decided_by,
            source="prompt_model_offline_replay_rollout_decision_controller",
        )
        controller_decision = "rollout_decision_recorded"
    elif apply:
        controller_decision = f"{controller_decision}_apply_blocked"
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_ROLLOUT_DECISION_CONTROLLER_PROFILE,
        "source": "generated_prompt_model_offline_replay_results",
        "controller_decision": controller_decision,
        "apply": apply,
        "prompt_key": prompt_key_value,
        "prompt_version": prompt_version_value,
        "prompt_schema_name": prompt_schema_name_value,
        "model": model_value,
        "requested_decision": decision_value,
        "blockers": blockers,
        "selected_gate_profile": selected_gate,
        "gate_profile": gate,
        "rollout_decision_record": record_result,
        "rollout_decision_written": record_result is not None,
        "rollout_config_changed": False,
        "offline_replay_executed_by_endpoint": False,
        "payload_bytes_read_by_endpoint": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "explicit_apply_required",
            "offline_replay_result_gate_required",
            "rollout_decision_ledger_only",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_offline_replay_executor",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_execution_plan_profile(
    db: Session,
    run_summaries: list[dict[str, object]],
    *,
    limit: int,
    replay_status: str | None,
    label_limit: int,
    min_label_coverage_ratio: float,
    min_holdout_sample_count: int,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    status_filter = _optional_compact_text(replay_status, max_length=32)
    min_samples = _required_non_negative_int(
        min_holdout_sample_count,
        field_name="min_holdout_sample_count",
    )
    holdout_package = _learning_holdout_dataset_package_profile(
        db,
        run_summaries,
        label_limit=label_limit,
        min_label_coverage_ratio=min_label_coverage_ratio,
    )
    query = db.query(GeneratedPromptModelOfflineReplayWorkItem)
    if status_filter is not None:
        query = query.filter(GeneratedPromptModelOfflineReplayWorkItem.replay_status == status_filter)
    rows = query.order_by(GeneratedPromptModelOfflineReplayWorkItem.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    available_holdout_count = _non_negative_int(holdout_package.get("labeled_holdout_sample_count"))
    package_status = _optional_str(holdout_package.get("package_status")) or "unknown"
    plan_items = [
        _prompt_model_offline_replay_execution_plan_item(
            row,
            available_holdout_count=available_holdout_count,
            package_status=package_status,
            min_holdout_sample_count=min_samples,
        )
        for row in rows
    ]
    readiness_counts: Counter[str] = Counter(
        str(item.get("execution_readiness", "unknown") or "unknown") for item in plan_items
    )
    blocker_counts: Counter[str] = Counter()
    for item in plan_items:
        blockers = item.get("blockers")
        if isinstance(blockers, list):
            for blocker in blockers:
                blocker_counts[str(blocker)] += 1
    ready_count = readiness_counts.get("ready_for_compact_metadata_replay", 0)
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_EXECUTION_PLAN_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items_and_holdout_dataset_package_profile",
        "replay_status_filter": status_filter,
        "work_item_limit": limit,
        "work_item_count": len(rows),
        "work_item_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "work_item_truncated": truncated,
        "ready_work_item_count": ready_count,
        "blocked_work_item_count": len(plan_items) - ready_count,
        "execution_readiness_counts": dict(sorted(readiness_counts.items())),
        "blocker_counts": dict(sorted(blocker_counts.items())),
        "min_holdout_sample_count": min_samples,
        "holdout_package_summary": {
            "profile": holdout_package.get("profile"),
            "dataset_id_hash_prefix": holdout_package.get("dataset_id_hash_prefix"),
            "package_status": package_status,
            "holdout_sample_count": holdout_package.get("holdout_sample_count"),
            "labeled_holdout_sample_count": holdout_package.get("labeled_holdout_sample_count"),
            "holdout_label_coverage_ratio": holdout_package.get("holdout_label_coverage_ratio"),
            "dataset_row_count": holdout_package.get("dataset_row_count"),
        },
        "execution_plan_items": plan_items,
        "execution_policy": {
            "read_only_execution_plan": True,
            "requires_holdout_dataset_package_ready": True,
            "requires_labeled_holdout_samples": True,
            "offline_replay_executed_by_endpoint": False,
            "generated_script_executed": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "read_only_offline_replay_execution_plan",
            "compact_holdout_dataset_package_gate",
            "bounded_offline_replay_work_item_sample",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_execution_plan_item(
    row: GeneratedPromptModelOfflineReplayWorkItem,
    *,
    available_holdout_count: int,
    package_status: str,
    min_holdout_sample_count: int,
) -> dict[str, object]:
    requested_holdout_count = _non_negative_int(getattr(row, "holdout_sample_count", 0))
    blockers: list[str] = []
    if package_status != "package_ready":
        blockers.append("holdout_dataset_package_not_ready")
    if available_holdout_count < min_holdout_sample_count:
        blockers.append("insufficient_labeled_holdout_samples")
    if requested_holdout_count <= 0:
        blockers.append("work_item_missing_holdout_sample_count")
    if requested_holdout_count > available_holdout_count:
        blockers.append("work_item_holdout_count_exceeds_labeled_package")
    readiness = "ready_for_compact_metadata_replay" if not blockers else "blocked_before_replay"
    work_item_key = _optional_str(getattr(row, "work_item_key", None)) or ""
    return {
        "profile": "mlflow-delta-inspired-generated-prompt-model-offline-replay-execution-plan-item-v1",
        "work_item_key_hash_prefix": hashlib.sha256(work_item_key.encode("utf-8")).hexdigest()[:16],
        "prompt_key": _optional_str(getattr(row, "prompt_key", None)),
        "prompt_version": _optional_str(getattr(row, "prompt_version", None)),
        "prompt_schema_name": _optional_str(getattr(row, "prompt_schema_name", None)),
        "model": _optional_str(getattr(row, "model", None)),
        "replay_kind": _optional_str(getattr(row, "replay_kind", None)),
        "replay_status": _optional_str(getattr(row, "replay_status", None)),
        "priority_score": _non_negative_int(getattr(row, "priority_score", 0)),
        "target_prompt_version": _optional_str(getattr(row, "target_prompt_version", None)),
        "trigger_reason_count": _non_negative_int(getattr(row, "trigger_reason_count", 0)),
        "requested_holdout_sample_count": requested_holdout_count,
        "available_labeled_holdout_sample_count": available_holdout_count,
        "candidate_run_count": _non_negative_int(getattr(row, "candidate_run_count", 0)),
        "execution_readiness": readiness,
        "blockers": blockers,
        "offline_replay_executed_by_endpoint": False,
        "payload_bytes_read_by_endpoint": False,
        "generated_script_executed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_url_returned": False,
        "raw_html_returned": False,
    }


def _prompt_model_offline_replay_result_record_response(
    *,
    result_row: GeneratedPromptModelOfflineReplayResult | None,
    work_item: GeneratedPromptModelOfflineReplayWorkItem | None,
    record_result: str,
    worker_id: str,
    recorded_at: datetime,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_RESULT_RECORD_PROFILE,
        "source": "generated_prompt_model_offline_replay_results",
        "record_result": record_result,
        "result_id": _int_summary_value(getattr(result_row, "id", None)) if result_row is not None else None,
        "work_item_id": _int_summary_value(getattr(work_item, "id", None)) if work_item is not None else None,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "recorded_at": recorded_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "result": _serialize_prompt_model_offline_replay_result(result_row) if result_row is not None else None,
        "work_item": _serialize_prompt_model_offline_replay_work_item(work_item) if work_item is not None else None,
        "execution_policy": {
            "result_ledger_write": record_result == "recorded",
            "offline_replay_executed_by_endpoint": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "limitations": [
            "result_record_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_result_metadata_only",
            "not_offline_replay_executor",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _prompt_model_offline_replay_process_claimed_response(
    *,
    row: GeneratedPromptModelOfflineReplayWorkItem | None,
    process_result: str,
    worker_id: str,
    processed_at: datetime,
    claim_token_hash_prefix: str | None,
    replay_counts: dict[str, object],
    result_record: dict[str, object] | None,
    completion_record: dict[str, object] | None,
    complete: bool,
) -> dict[str, object]:
    return {
        "profile": PROMPT_MODEL_OFFLINE_REPLAY_WORK_ITEM_PROCESS_CLAIMED_PROFILE,
        "source": "generated_prompt_model_offline_replay_work_items",
        "process_result": process_result,
        "work_item_id": _int_summary_value(getattr(row, "id", None)) if row is not None else None,
        "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
        "processed_at": processed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "complete_requested": complete,
        "replay_counts": replay_counts,
        "result_record": result_record,
        "completion_record": completion_record,
        "work_item": _serialize_prompt_model_offline_replay_work_item(row) if row is not None else None,
        "execution_policy": {
            "claim_token_required": True,
            "compact_metadata_replay_processed": process_result.startswith("metadata_replay"),
            "result_ledger_write": isinstance(result_record, dict)
            and result_record.get("record_result") in {"recorded", "existing_result"},
            "completion_record_write": isinstance(completion_record, dict)
            and completion_record.get("completion_result") in {"completed", "failed"},
            "offline_replay_executed_by_endpoint": False,
            "generated_script_executed": False,
            "payload_bytes_read_by_endpoint": False,
            "prompt_config_changed": False,
            "model_registry_write": False,
        },
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_metadata_replay_processor",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "result_ledger_write_only",
            "optional_completion_record",
            "not_generated_script_execution",
            "not_payload_reader",
            "not_prompt_config_writer",
            "not_model_registry",
            "not_auto_rollback",
            "not_training_job",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
            "raw_html_not_returned",
        ],
    }


def _strip_prompt_model_offline_replay_raw_claim_tokens(value: object) -> object:
    if isinstance(value, dict):
        sanitized: dict[str, object] = {}
        for key, item in value.items():
            if key == "claim_token":
                continue
            sanitized[key] = _strip_prompt_model_offline_replay_raw_claim_tokens(item)
        return sanitized
    if isinstance(value, list):
        return [_strip_prompt_model_offline_replay_raw_claim_tokens(item) for item in value]
    return value


def _prompt_model_offline_replay_result_key(
    *,
    work_item_id: int,
    claim_token_hash_prefix: str | None,
    result_status: str,
    replayed_sample_count: int,
    passed_sample_count: int,
    failed_sample_count: int,
    error_count: int,
) -> str:
    payload = {
        "work_item_id": work_item_id,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "result_status": result_status,
        "replayed_sample_count": replayed_sample_count,
        "passed_sample_count": passed_sample_count,
        "failed_sample_count": failed_sample_count,
        "error_count": error_count,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"prompt-model-offline-replay-result:{digest[:40]}"


def _compact_prompt_model_trigger_reasons(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    reasons: list[str] = []
    for item in value:
        reason = _optional_str(item)
        if reason is None:
            continue
        if len(reason) > 80 or any(marker in reason for marker in ("://", "\n", "\r", "\t", " ")):
            continue
        reasons.append(reason)
    return list(dict.fromkeys(reasons))[:SCORECARD_PROFILE_ITEM_LIMIT]


def _prompt_model_offline_replay_work_item_key(
    *,
    prompt_key: str,
    prompt_version: str,
    prompt_schema_name: str,
    model: str,
    replay_kind: str,
    target_prompt_version: str | None,
    trigger_reasons: list[str],
) -> str:
    payload = {
        "prompt_key": prompt_key,
        "prompt_version": prompt_version,
        "prompt_schema_name": prompt_schema_name,
        "model": model,
        "replay_kind": replay_kind,
        "target_prompt_version": target_prompt_version,
        "trigger_reasons": trigger_reasons,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"prompt-model-offline-replay:{digest[:40]}"


def _serialize_prompt_model_offline_replay_work_item(
    row: GeneratedPromptModelOfflineReplayWorkItem,
) -> dict[str, object]:
    claimed_at = getattr(row, "claimed_at", None)
    claim_expires_at = getattr(row, "claim_expires_at", None)
    last_heartbeat_at = getattr(row, "last_heartbeat_at", None)
    completed_at = getattr(row, "completed_at", None)
    return {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-row-v1",
        "work_item_key_hash_prefix": hashlib.sha256(row.work_item_key.encode("utf-8")).hexdigest()[:16],
        "prompt_key": row.prompt_key,
        "prompt_version": row.prompt_version,
        "prompt_schema_name": row.prompt_schema_name,
        "model": row.model,
        "provider": row.provider,
        "replay_kind": row.replay_kind,
        "replay_status": row.replay_status,
        "priority_score": row.priority_score,
        "target_prompt_version": row.target_prompt_version,
        "evidence_source": row.evidence_source,
        "trigger_reason_count": row.trigger_reason_count,
        "holdout_sample_count": row.holdout_sample_count,
        "candidate_run_count": row.candidate_run_count,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "worker_id": _optional_str(getattr(row, "worker_id", None)),
        "claimed_at": claimed_at.isoformat() if isinstance(claimed_at, datetime) else None,
        "claim_expires_at": claim_expires_at.isoformat() if isinstance(claim_expires_at, datetime) else None,
        "last_heartbeat_at": last_heartbeat_at.isoformat() if isinstance(last_heartbeat_at, datetime) else None,
        "completed_at": completed_at.isoformat() if isinstance(completed_at, datetime) else None,
        "attempt_count": _int_summary_value(getattr(row, "attempt_count", None)) or 0,
        "claim_token_hash_prefix": _optional_str(getattr(row, "claim_token_hash_prefix", None)),
        "offline_replay_executed": False,
        "payload_bytes_read": False,
        "prompt_config_changed": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
    }


def _serialize_prompt_model_offline_replay_result(
    row: GeneratedPromptModelOfflineReplayResult,
) -> dict[str, object]:
    created_at = getattr(row, "created_at", None)
    return {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-row-v1",
        "result_key_hash_prefix": hashlib.sha256(row.result_key.encode("utf-8")).hexdigest()[:16],
        "work_item_id": _int_summary_value(getattr(row, "work_item_id", None)),
        "work_item_key_hash_prefix": _optional_str(getattr(row, "work_item_key_hash_prefix", None)),
        "prompt_key": row.prompt_key,
        "prompt_version": row.prompt_version,
        "prompt_schema_name": row.prompt_schema_name,
        "model": row.model,
        "provider": row.provider,
        "replay_kind": row.replay_kind,
        "result_status": row.result_status,
        "replayed_sample_count": row.replayed_sample_count,
        "passed_sample_count": row.passed_sample_count,
        "failed_sample_count": row.failed_sample_count,
        "error_count": row.error_count,
        "score_pass_rate": row.score_pass_rate,
        "evidence_source": row.evidence_source,
        "artifact_digest_prefix": _optional_str(getattr(row, "artifact_digest_prefix", None)),
        "worker_id_hash_prefix": _optional_str(getattr(row, "worker_id_hash_prefix", None)),
        "claim_token_hash_prefix": _optional_str(getattr(row, "claim_token_hash_prefix", None)),
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else None,
        "offline_replay_executed_by_endpoint": False,
        "payload_bytes_read_by_endpoint": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "request_input_returned": False,
        "raw_urls_returned": False,
        "raw_html_returned": False,
        "api_key_returned": False,
    }


def _prompt_model_offline_replay_claim_expired(row: object, observed_at: datetime) -> bool:
    if _optional_str(getattr(row, "replay_status", None)) != "claimed":
        return False
    claim_expires_at = getattr(row, "claim_expires_at", None)
    if not isinstance(claim_expires_at, datetime):
        return False
    if claim_expires_at.tzinfo is None:
        claim_expires_at = claim_expires_at.replace(tzinfo=timezone.utc)
    return claim_expires_at < observed_at


def _required_prompt_model_offline_replay_worker_stage(value: object) -> str:
    stage = _optional_compact_text(value, max_length=64)
    allowed_stages = {"claimed", "loading_holdout", "running_replay", "scoring", "recording", "completing"}
    if stage not in allowed_stages:
        raise ValueError("worker_stage must be claimed, loading_holdout, running_replay, scoring, recording, or completing")
    return stage


def _required_prompt_model_offline_replay_completion_status(value: object) -> str:
    status = _optional_compact_text(value, max_length=32)
    if status not in {"completed", "failed"}:
        raise ValueError("completion_status must be completed or failed")
    return status


def _required_prompt_model_offline_replay_result_status(value: object) -> str:
    status = _optional_compact_text(value, max_length=32)
    if status not in {"passed", "failed", "partial", "error"}:
        raise ValueError("result_status must be passed, failed, partial, or error")
    return status


def _bounded_non_negative_count(value: object, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a non-negative integer") from exc
    if parsed < 0 or parsed > 1_000_000:
        raise ValueError(f"{field_name} must be between 0 and 1000000")
    return parsed


def _optional_artifact_digest_prefix(value: object) -> str | None:
    text = _optional_str(value)
    if text is None:
        return None
    if len(text) > 32 or not all(character in "0123456789abcdefABCDEF" for character in text):
        raise ValueError("artifact_digest_prefix must be a hexadecimal prefix of 32 characters or fewer")
    return text.lower()


def _compact_prompt_model_offline_replay_progress_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    allowed_keys = {
        "replay_candidate_count",
        "holdout_sample_count",
        "completed_sample_count",
        "failed_sample_count",
        "score_pass_count",
        "score_fail_count",
        "error_kind",
        "failure_reason",
        "result_kind",
        "artifact_digest_prefix",
    }
    summary: dict[str, object] = {}
    for key in sorted(allowed_keys):
        item = value.get(key)
        if isinstance(item, bool):
            summary[key] = item
        elif isinstance(item, int) and not isinstance(item, bool):
            summary[key] = max(0, item)
        elif isinstance(item, float) and math.isfinite(item) and item >= 0:
            summary[key] = item
        elif isinstance(item, str):
            text = item.strip()
            if text and len(text) <= 120 and "://" not in text and all(ch not in text for ch in "\n\r\t"):
                summary[key] = text
    return summary


def _compact_learning_snapshot_export_progress_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    allowed_keys = {
        "row_count",
        "training_row_count",
        "holdout_row_count",
        "labeled_holdout_row_count",
        "byte_count",
        "part_count",
        "manifest_digest_prefix",
        "content_digest_prefix",
        "result_kind",
        "failure_reason",
    }
    summary: dict[str, object] = {}
    for key in sorted(allowed_keys):
        item = value.get(key)
        if isinstance(item, bool):
            summary[key] = item
        elif isinstance(item, int) and not isinstance(item, bool):
            summary[key] = max(0, item)
        elif isinstance(item, float) and math.isfinite(item) and item >= 0:
            summary[key] = item
        elif isinstance(item, str):
            text = item.strip()
            if text and len(text) <= 120 and "://" not in text and all(ch not in text for ch in "\n\r\t"):
                summary[key] = text
    return summary


def _identity_hash_prefix_or_none(value: object) -> str | None:
    text = _optional_str(value)
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _invalid_non_negative_float(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return True
    return value < 0


def _ai_call_token_budget_summary(*, total_tokens: int, token_budget: int | None) -> dict[str, object]:
    if token_budget is None:
        return {
            "profile": "openai-responses-generated-ai-call-token-budget-summary-v1",
            "budget_status": "not_configured",
            "token_budget": None,
            "total_tokens": total_tokens,
            "remaining_tokens": None,
            "over_budget_tokens": 0,
            "budget_used_ratio": None,
            "budget_scope": "recent_input_run_window",
            "enforcement": "scorecard_only",
        }
    over_budget_tokens = max(0, total_tokens - token_budget)
    remaining_tokens = max(0, token_budget - total_tokens)
    return {
        "profile": "openai-responses-generated-ai-call-token-budget-summary-v1",
        "budget_status": "over_budget" if over_budget_tokens else "within_budget",
        "token_budget": token_budget,
        "total_tokens": total_tokens,
        "remaining_tokens": remaining_tokens,
        "over_budget_tokens": over_budget_tokens,
        "budget_used_ratio": round(total_tokens / token_budget, 4),
        "budget_scope": "recent_input_run_window",
        "enforcement": "scorecard_only",
    }


def _ai_call_price_estimate_summary(
    *,
    total_input_tokens: int,
    total_output_tokens: int,
    input_token_price_usd_per_million: float | None,
    output_token_price_usd_per_million: float | None,
) -> dict[str, object]:
    configured = (
        input_token_price_usd_per_million is not None
        or output_token_price_usd_per_million is not None
    )
    input_price = float(input_token_price_usd_per_million or 0.0)
    output_price = float(output_token_price_usd_per_million or 0.0)
    input_cost = total_input_tokens * input_price / 1_000_000
    output_cost = total_output_tokens * output_price / 1_000_000
    return {
        "profile": "openai-responses-generated-ai-call-price-estimate-summary-v1",
        "estimate_status": "configured" if configured else "not_configured",
        "price_source": "operator_supplied_query_parameters" if configured else None,
        "price_scope": "recent_input_run_window",
        "authoritative_price_table": False,
        "input_token_price_usd_per_million": input_token_price_usd_per_million,
        "output_token_price_usd_per_million": output_token_price_usd_per_million,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "estimated_input_cost_usd": round(input_cost, 6) if configured else None,
        "estimated_output_cost_usd": round(output_cost, 6) if configured else None,
        "estimated_total_cost_usd": round(input_cost + output_cost, 6) if configured else None,
        "enforcement": "scorecard_only",
    }


def _ai_call_response_cache_summary(
    *,
    ai_call_count: int,
    observed_count: int,
    hit_count: int,
    write_count: int,
    provider_skip_count: int,
) -> dict[str, object]:
    return {
        "profile": "openai-responses-generated-ai-call-response-cache-summary-v1",
        "source": "ai_call.response_cache",
        "scope": "recent_input_run_window",
        "ai_call_count": ai_call_count,
        "response_cache_observed_count": observed_count,
        "response_cache_missing_count": max(0, ai_call_count - observed_count),
        "cache_hit_count": hit_count,
        "cache_write_count": write_count,
        "provider_call_skipped_count": provider_skip_count,
        "cache_hit_ratio": round(hit_count / observed_count, 4) if observed_count else 0.0,
        "provider_skip_ratio": round(provider_skip_count / ai_call_count, 4) if ai_call_count else 0.0,
        "observation": "compact_metadata_only",
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
    }


def _record_ai_call_quota_ledger(
    db: Session,
    rows: list[GeneratedScriptRun],
    *,
    commit: bool = True,
) -> dict[str, object]:
    candidate_count = 0
    if _is_sqlalchemy_session(db):
        for row in rows:
            run_id = getattr(row, "id", None)
            if not isinstance(run_id, int):
                continue
            candidate_count += sum(1 for _stage, _ai_call in _iter_run_ai_calls(row))
        return {
            "profile": "openai-responses-generated-ai-call-quota-ledger-record-v1",
            "source": "ephemeral_generated_script_run.ai_call",
            "input_run_count": len(rows),
            "candidate_ai_call_count": candidate_count,
            "inserted_ledger_count": 0,
            "existing_ledger_count": 0,
            "ledger_profiles": [],
            "ledger_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
            "ledger_profile_count": 0,
            "ledger_profile_total_count": 0,
            "ledger_profile_truncated": False,
            "record_status": "not_persisted_removed_ledger",
            "removed_table": "generated_ai_call_quota_ledgers",
            "removed_ledger_table_query": False,
            "execution_policy": {
                "ledger_write": False,
                "idempotency_key": "run_id_stage_prompt_model_digest",
                "compact_metadata_only": True,
                "request_input_returned": False,
                "prompt_text_returned": False,
                "completion_text_returned": False,
                "raw_url_returned": False,
                "api_key_returned": False,
            },
            "limitations": [
                "ephemeral_generation_only",
                "removed_quota_ledger_not_persisted",
                "not_provider_billing_source",
                "not_budget_enforcement",
                "not_authoritative_price_estimate",
                "raw_prompts_not_returned",
                "raw_completions_not_returned",
                "raw_urls_not_returned",
            ],
        }
    inserted_rows: list[GeneratedAiCallQuotaLedger] = []
    existing_rows: list[GeneratedAiCallQuotaLedger] = []
    for row in rows:
        run_id = getattr(row, "id", None)
        if not isinstance(run_id, int):
            continue
        for stage, ai_call in _iter_run_ai_calls(row):
            candidate_count += 1
            quota_entry_key = _ai_call_quota_entry_key(run_id=run_id, stage=stage, ai_call=ai_call)
            existing = (
                db.query(GeneratedAiCallQuotaLedger)
                .filter(GeneratedAiCallQuotaLedger.quota_entry_key == quota_entry_key)
                .first()
            )
            if existing is not None:
                existing_rows.append(existing)
                continue
            usage = ai_call.get("usage")
            if not isinstance(usage, dict):
                usage = {}
            input_tokens = _non_negative_int(usage.get("input_tokens"))
            output_tokens = _non_negative_int(usage.get("output_tokens"))
            total_tokens = _non_negative_int(usage.get("total_tokens")) or input_tokens + output_tokens
            response_cache = ai_call.get("response_cache")
            if not isinstance(response_cache, dict):
                response_cache = {}
            ledger_row = GeneratedAiCallQuotaLedger(
                quota_entry_key=quota_entry_key,
                run_id=run_id,
                stage=stage,
                provider=_optional_str(getattr(row, "provider", None)) or _optional_str(ai_call.get("provider")),
                model=_optional_str(ai_call.get("model")),
                prompt_key=_optional_str(ai_call.get("prompt_key")),
                prompt_version=_optional_str(ai_call.get("prompt_version")),
                prompt_schema_name=_optional_str(ai_call.get("prompt_schema_name")),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                attempt_count=_non_negative_int(ai_call.get("attempt_count")),
                duration_ms=_non_negative_int(ai_call.get("duration_ms")),
                cache_hit=response_cache.get("cache_hit") is True,
                provider_call_skipped=response_cache.get("provider_call_skipped") is True,
            )
            db.add(ledger_row)
            inserted_rows.append(ledger_row)
    if inserted_rows and commit:
        db.commit()
    profile_rows = [*inserted_rows, *existing_rows]
    ledger_profiles = [
        _serialize_ai_call_quota_ledger_row(row) for row in profile_rows[:SCORECARD_PROFILE_ITEM_LIMIT]
    ]
    return {
        "profile": "openai-responses-generated-ai-call-quota-ledger-record-v1",
        "source": "ephemeral_generated_script_run.ai_call",
        "input_run_count": len(rows),
        "candidate_ai_call_count": candidate_count,
        "inserted_ledger_count": len(inserted_rows),
        "existing_ledger_count": len(existing_rows),
        "ledger_profiles": ledger_profiles,
        "ledger_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "ledger_profile_count": len(ledger_profiles),
        "ledger_profile_total_count": len(profile_rows),
        "ledger_profile_truncated": len(profile_rows) > SCORECARD_PROFILE_ITEM_LIMIT,
        "execution_policy": {
            "ledger_write": True,
            "idempotency_key": "run_id_stage_prompt_model_digest",
            "compact_metadata_only": True,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_url_returned": False,
            "api_key_returned": False,
        },
        "limitations": [
            "ephemeral_generation_only",
            "compat_quota_ledger_rows_only",
            "not_provider_billing_source",
            "not_budget_enforcement",
            "not_authoritative_price_estimate",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
        ],
    }


def _enforce_ai_call_token_quota(
    db: Session,
    *,
    max_tokens: int,
    window_seconds: int,
    requested_tokens: int,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(max_tokens, bool) or max_tokens < 1:
        raise ValueError("max_tokens must be a positive integer")
    if isinstance(window_seconds, bool) or window_seconds < 1:
        raise ValueError("window_seconds must be a positive integer")
    if isinstance(requested_tokens, bool) or requested_tokens < 0:
        raise ValueError("requested_tokens must be a non-negative integer")
    effective_now = now or datetime.now(timezone.utc)
    if effective_now.tzinfo is None:
        effective_now = effective_now.replace(tzinfo=timezone.utc)
    window_started_at = effective_now - timedelta(seconds=window_seconds)
    if _is_sqlalchemy_session(db):
        projected_tokens = requested_tokens
        over_budget_tokens = max(0, projected_tokens - max_tokens)
        return {
            "profile": AI_CALL_TOKEN_QUOTA_ENFORCEMENT_PROFILE,
            "decision": "blocked",
            "enforcement": "pre_workflow_api_gate",
            "source": "generated_ai_call_quota_ledger",
            "quota_scope": "generated_scripts_api_global_recent_time_window",
            "window_seconds": window_seconds,
            "window_started_at": window_started_at.isoformat(),
            "observed_ledger_entry_count": 0,
            "used_tokens": 0,
            "requested_tokens": requested_tokens,
            "projected_tokens": projected_tokens,
            "max_tokens": max_tokens,
            "remaining_tokens": max(0, max_tokens - projected_tokens),
            "over_budget_tokens": over_budget_tokens,
            "block_reasons": ["removed_quota_ledger_unavailable"],
            "removed_table": "generated_ai_call_quota_ledgers",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_url_returned": False,
            "api_key_returned": False,
            "limitations": [
                "generated_scripts_api_entrypoint_only",
                "removed_quota_ledger_unavailable",
                "global_quota_only",
                "not_tenant_scoped",
                "not_task_scoped",
                "not_provider_billing_source",
                "not_distributed_counter",
            ],
        }
    recent_total_tokens, recent_entry_count = (
        db.query(
            func.coalesce(func.sum(GeneratedAiCallQuotaLedger.total_tokens), 0),
            func.count(GeneratedAiCallQuotaLedger.id),
        )
        .filter(GeneratedAiCallQuotaLedger.created_at >= window_started_at)
        .one()
    )
    used_tokens = _non_negative_int(recent_total_tokens)
    entry_count = _non_negative_int(recent_entry_count)
    projected_tokens = used_tokens + requested_tokens
    over_budget_tokens = max(0, projected_tokens - max_tokens)
    return {
        "profile": AI_CALL_TOKEN_QUOTA_ENFORCEMENT_PROFILE,
        "decision": "blocked" if over_budget_tokens else "allowed",
        "enforcement": "pre_workflow_api_gate",
        "source": "generated_ai_call_quota_ledger",
        "quota_scope": "generated_scripts_api_global_recent_time_window",
        "window_seconds": window_seconds,
        "window_started_at": window_started_at.isoformat(),
        "observed_ledger_entry_count": entry_count,
        "used_tokens": used_tokens,
        "requested_tokens": requested_tokens,
        "projected_tokens": projected_tokens,
        "max_tokens": max_tokens,
        "remaining_tokens": max(0, max_tokens - projected_tokens),
        "over_budget_tokens": over_budget_tokens,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_url_returned": False,
        "api_key_returned": False,
        "limitations": [
            "generated_scripts_api_entrypoint_only",
            "compact_quota_ledger_only",
            "global_quota_only",
            "not_tenant_scoped",
            "not_task_scoped",
            "not_provider_billing_source",
            "not_distributed_counter",
        ],
    }


def _enforce_ai_budget_approval(
    db: Session,
    *,
    budget_scope: str,
    requested_tokens: int = 0,
    requested_cost: float = 0.0,
    provider: str | None = None,
    model: str | None = None,
    provider_stage: str | None = None,
    now: datetime | None = None,
    lookback_seconds: int = 3600,
    approval_limit: int = 1000,
) -> dict[str, object]:
    budget_scope_value = _required_compact_text(budget_scope, field_name="budget_scope", max_length=80).lower()
    provider_value = _optional_compact_text(provider, max_length=64)
    provider_value = provider_value.lower() if provider_value is not None else None
    model_value = _optional_compact_text(model, max_length=120)
    provider_stage_value = _optional_compact_text(provider_stage, max_length=64)
    if isinstance(requested_tokens, bool) or not isinstance(requested_tokens, int) or requested_tokens < 0:
        raise ValueError("requested_tokens must be a non-negative integer")
    requested_cost_value = _required_non_negative_float(requested_cost, field_name="requested_cost")
    if isinstance(lookback_seconds, bool) or lookback_seconds < 1:
        raise ValueError("lookback_seconds must be a positive integer")
    if isinstance(approval_limit, bool) or approval_limit < 1:
        raise ValueError("approval_limit must be a positive integer")
    effective_now = now or datetime.now(timezone.utc)
    if effective_now.tzinfo is None:
        effective_now = effective_now.replace(tzinfo=timezone.utc)

    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_BUDGET_APPROVAL_ENFORCEMENT_PROFILE,
            "decision": "blocked",
            "enforcement": "pre_workflow_api_gate",
            "source": "generated_ai_budget_approvals",
            "quota_ledger_source": "generated_ai_call_quota_ledger",
            "budget_scope": budget_scope_value,
            "provider": provider_value,
            "model": model_value,
            "provider_stage": provider_stage_value,
            "approval_limit": approval_limit,
            "approval_count": 0,
            "approval_total_count_in_sample": 0,
            "approval_truncated": False,
            "approved_token_budget": 0,
            "approved_cost_budget": 0.0,
            "requested_tokens": requested_tokens,
            "requested_cost": requested_cost_value,
            "used_tokens": 0,
            "projected_tokens": requested_tokens,
            "remaining_tokens": 0,
            "over_budget_tokens": requested_tokens if requested_tokens > 0 else 0,
            "observed_ledger_entry_count": 0,
            "ledger_window_started_at": (effective_now - timedelta(seconds=lookback_seconds)).isoformat(),
            "checked_at": effective_now.isoformat(),
            "block_reasons": ["removed_budget_approval_ledger_unavailable"],
            "removed_tables": ["generated_ai_budget_approvals", "generated_ai_call_quota_ledgers"],
            "removed_ledger_table_query": False,
            "requester_identity_returned": False,
            "approver_identity_returned": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "raw_url_returned": False,
            "api_key_returned": False,
            "limitations": [
                "generated_scripts_api_entrypoint_only",
                "removed_budget_approval_ledger_unavailable",
                "global_scope_only",
                "not_tenant_scoped",
                "not_task_scoped",
                "not_distributed_counter",
                "cost_budget_request_estimate_only",
            ],
        }

    rows = (
        db.query(GeneratedAiBudgetApproval)
        .filter(GeneratedAiBudgetApproval.budget_scope == budget_scope_value)
        .filter(GeneratedAiBudgetApproval.approval_status == "approved")
        .order_by(GeneratedAiBudgetApproval.created_at.desc())
        .limit(approval_limit + 1)
        .all()
    )
    approvals_truncated = len(rows) > approval_limit
    rows = rows[:approval_limit]
    active_rows = [
        row
        for row in rows
        if _ai_budget_approval_row_matches_request(
            row,
            provider=provider_value,
            model=model_value,
            now=effective_now,
        )
    ]
    approved_token_budget = sum(_non_negative_int(getattr(row, "token_budget", 0)) for row in active_rows)
    approved_cost_budget = round(
        sum(_non_negative_float_or_zero(getattr(row, "cost_budget", 0.0)) for row in active_rows),
        6,
    )
    ledger_window_started_at = _ai_budget_approval_ledger_window_start(
        active_rows,
        now=effective_now,
        lookback_seconds=lookback_seconds,
    )
    used_tokens = 0
    observed_ledger_entry_count = 0
    if requested_tokens > 0 and approved_token_budget > 0:
        ledger_query = db.query(
            func.coalesce(func.sum(GeneratedAiCallQuotaLedger.total_tokens), 0),
            func.count(GeneratedAiCallQuotaLedger.id),
        ).filter(GeneratedAiCallQuotaLedger.created_at >= ledger_window_started_at)
        if provider_value is not None:
            ledger_query = ledger_query.filter(GeneratedAiCallQuotaLedger.provider == provider_value)
        if model_value is not None:
            ledger_query = ledger_query.filter(GeneratedAiCallQuotaLedger.model == model_value)
        used_tokens_raw, entry_count_raw = ledger_query.one()
        used_tokens = _non_negative_int(used_tokens_raw)
        observed_ledger_entry_count = _non_negative_int(entry_count_raw)
    projected_tokens = used_tokens + requested_tokens

    block_reasons: list[str] = []
    if not active_rows:
        block_reasons.append("missing_active_approved_budget")
    if requested_tokens > 0 and approved_token_budget <= 0:
        block_reasons.append("missing_approved_token_budget")
    if requested_tokens > 0 and approved_token_budget > 0 and projected_tokens > approved_token_budget:
        block_reasons.append("token_budget_exceeded")
    if requested_cost_value > 0 and approved_cost_budget <= 0:
        block_reasons.append("missing_approved_cost_budget")
    if requested_cost_value > 0 and approved_cost_budget > 0 and requested_cost_value > approved_cost_budget:
        block_reasons.append("request_cost_exceeds_approved_cost_budget")
    decision = "blocked" if block_reasons else "allowed"
    return {
        "profile": AI_BUDGET_APPROVAL_ENFORCEMENT_PROFILE,
        "decision": decision,
        "enforcement": "pre_workflow_api_gate",
        "source": "generated_ai_budget_approvals",
        "quota_ledger_source": "generated_ai_call_quota_ledger",
        "budget_scope": budget_scope_value,
        "provider": provider_value,
        "model": model_value,
        "provider_stage": provider_stage_value,
        "approval_limit": approval_limit,
        "approval_count": len(active_rows),
        "approval_total_count_in_sample": len(rows) + (1 if approvals_truncated else 0),
        "approval_truncated": approvals_truncated,
        "approved_token_budget": approved_token_budget,
        "approved_cost_budget": approved_cost_budget,
        "requested_tokens": requested_tokens,
        "requested_cost": requested_cost_value,
        "used_tokens": used_tokens,
        "projected_tokens": projected_tokens,
        "remaining_tokens": max(0, approved_token_budget - projected_tokens) if approved_token_budget else 0,
        "over_budget_tokens": max(0, projected_tokens - approved_token_budget) if approved_token_budget else 0,
        "observed_ledger_entry_count": observed_ledger_entry_count,
        "ledger_window_started_at": ledger_window_started_at.isoformat(),
        "checked_at": effective_now.isoformat(),
        "block_reasons": block_reasons,
        "requester_identity_returned": False,
        "approver_identity_returned": False,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "raw_url_returned": False,
        "api_key_returned": False,
        "limitations": [
            "generated_scripts_api_entrypoint_only",
            "compact_budget_approval_metadata_only",
            "global_scope_only",
            "not_tenant_scoped",
            "not_task_scoped",
            "not_distributed_counter",
            "cost_budget_request_estimate_only",
        ],
    }


def _ai_budget_approval_row_matches_request(
    row: GeneratedAiBudgetApproval,
    *,
    provider: str | None,
    model: str | None,
    now: datetime,
) -> bool:
    row_provider = getattr(row, "provider", None)
    row_model = getattr(row, "model", None)
    if row_provider is not None and row_provider != provider:
        return False
    if row_model is not None and row_model != model:
        return False
    period_start = getattr(row, "budget_period_start", None)
    period_end = getattr(row, "budget_period_end", None)
    if isinstance(period_start, datetime) and period_start.tzinfo is None:
        period_start = period_start.replace(tzinfo=timezone.utc)
    if isinstance(period_end, datetime) and period_end.tzinfo is None:
        period_end = period_end.replace(tzinfo=timezone.utc)
    if isinstance(period_start, datetime) and period_start > now:
        return False
    if isinstance(period_end, datetime) and period_end <= now:
        return False
    return True


def _ai_budget_approval_ledger_window_start(
    rows: list[GeneratedAiBudgetApproval],
    *,
    now: datetime,
    lookback_seconds: int,
) -> datetime:
    fallback = now - timedelta(seconds=lookback_seconds)
    starts = []
    for row in rows:
        period_start = getattr(row, "budget_period_start", None)
        if isinstance(period_start, datetime):
            if period_start.tzinfo is None:
                period_start = period_start.replace(tzinfo=timezone.utc)
            starts.append(period_start)
    if not starts:
        return fallback
    return min(starts)


def _non_negative_float_or_zero(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        return 0.0
    return parsed


def _record_ai_provider_price_version(
    db: Session,
    *,
    provider: str,
    model: str,
    price_version: str,
    input_token_price_per_million: float,
    output_token_price_per_million: float,
    currency: str = "USD",
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
    source: str | None = None,
    status: str = "active",
) -> dict[str, object]:
    provider_value = _required_compact_text(provider, field_name="provider", max_length=64).lower()
    model_value = _required_compact_text(model, field_name="model", max_length=120)
    price_version_value = _required_compact_text(price_version, field_name="price_version", max_length=64)
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    status_value = _required_compact_text(status, field_name="status", max_length=32).lower()
    source_value = _optional_compact_text(source, max_length=120)
    input_price = _required_non_negative_float(
        input_token_price_per_million,
        field_name="input_token_price_per_million",
    )
    output_price = _required_non_negative_float(
        output_token_price_per_million,
        field_name="output_token_price_per_million",
    )
    if effective_from is not None and effective_from.tzinfo is None:
        effective_from = effective_from.replace(tzinfo=timezone.utc)
    if effective_to is not None and effective_to.tzinfo is None:
        effective_to = effective_to.replace(tzinfo=timezone.utc)
    if effective_from is not None and effective_to is not None and effective_to <= effective_from:
        raise ValueError("effective_to must be after effective_from")
    price_version_key = _ai_provider_price_version_key(
        provider=provider_value,
        model=model_value,
        price_version=price_version_value,
        currency=currency_value,
        input_token_price_per_million=input_price,
        output_token_price_per_million=output_price,
        effective_from=effective_from,
        effective_to=effective_to,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_PROVIDER_PRICE_VERSION_RECORD_PROFILE,
            "record_status": "not_persisted_removed_ledger",
            "price_version_key_hash_prefix": hashlib.sha256(price_version_key.encode("utf-8")).hexdigest()[:16],
            "provider": provider_value,
            "model": model_value,
            "currency": currency_value,
            "status": status_value,
            "removed_table": "generated_ai_provider_price_versions",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }
    existing = (
        db.query(GeneratedAiProviderPriceVersion)
        .filter(GeneratedAiProviderPriceVersion.price_version_key == price_version_key)
        .first()
    )
    if existing is not None:
        return {
            "profile": AI_PROVIDER_PRICE_VERSION_RECORD_PROFILE,
            "record_status": "existing",
            "price_version": _serialize_ai_provider_price_version(existing),
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }
    row = GeneratedAiProviderPriceVersion(
        price_version_key=price_version_key,
        provider=provider_value,
        model=model_value,
        price_version=price_version_value,
        currency=currency_value,
        input_token_price_per_million=input_price,
        output_token_price_per_million=output_price,
        effective_from=effective_from,
        effective_to=effective_to,
        status=status_value,
        source=source_value,
        price_json={
            "profile": "openai-responses-generated-ai-provider-price-version-entry-v1",
            "price_source": source_value,
            "operator_recorded": True,
            "provider_billing_reconciled": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": AI_PROVIDER_PRICE_VERSION_RECORD_PROFILE,
        "record_status": "inserted",
        "price_version": _serialize_ai_provider_price_version(row),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
    }


def _ai_provider_price_table_profile(
    db: Session,
    *,
    limit: int,
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    provider_value = _optional_compact_text(provider, max_length=64)
    model_value = _optional_compact_text(model, max_length=120)
    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_PROVIDER_PRICE_TABLE_PROFILE,
            "price_source": "generated_ai_provider_price_versions",
            "authoritative_price_table": False,
            "provider_filter": provider_value.lower() if provider_value is not None else None,
            "model_filter": model_value,
            "price_version_count": 0,
            "active_price_version_count": 0,
            "price_version_limit": limit,
            "price_version_total_count_in_sample": 0,
            "price_version_truncated": False,
            "price_versions": [],
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_ai_provider_price_versions",
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_price_version_ledger_unavailable",
                "not_provider_billing_reconciliation",
                "not_automatic_provider_price_sync",
                "bounded_price_version_sample",
            ],
        }
    query = db.query(GeneratedAiProviderPriceVersion)
    if provider_value is not None:
        query = query.filter(GeneratedAiProviderPriceVersion.provider == provider_value.lower())
    if model_value is not None:
        query = query.filter(GeneratedAiProviderPriceVersion.model == model_value)
    rows = query.order_by(GeneratedAiProviderPriceVersion.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    active_count = sum(1 for row in rows if getattr(row, "status", None) == "active")
    return {
        "profile": AI_PROVIDER_PRICE_TABLE_PROFILE,
        "price_source": "generated_ai_provider_price_versions",
        "authoritative_price_table": True,
        "provider_filter": provider_value.lower() if provider_value is not None else None,
        "model_filter": model_value,
        "price_version_count": len(rows),
        "active_price_version_count": active_count,
        "price_version_limit": limit,
        "price_version_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "price_version_truncated": truncated,
        "price_versions": [_serialize_ai_provider_price_version(row) for row in rows],
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "operator_recorded_price_versions",
            "not_provider_billing_reconciliation",
            "not_automatic_provider_price_sync",
            "bounded_price_version_sample",
        ],
    }


def _ai_provider_price_version_key(
    *,
    provider: str,
    model: str,
    price_version: str,
    currency: str,
    input_token_price_per_million: float,
    output_token_price_per_million: float,
    effective_from: datetime | None,
    effective_to: datetime | None,
) -> str:
    payload = {
        "provider": provider,
        "model": model,
        "price_version": price_version,
        "currency": currency,
        "input_token_price_per_million": round(float(input_token_price_per_million), 10),
        "output_token_price_per_million": round(float(output_token_price_per_million), 10),
        "effective_from": effective_from.isoformat() if effective_from is not None else None,
        "effective_to": effective_to.isoformat() if effective_to is not None else None,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"ai-provider-price:{digest[:40]}"


def _record_ai_provider_billing_reconciliation(
    db: Session,
    *,
    provider: str,
    billing_period_start: datetime,
    billing_period_end: datetime,
    provider_billed_cost: float,
    currency: str = "USD",
    source: str | None = None,
    ledger_limit: int = 10_000,
    tolerance_cost: float = 0.01,
) -> dict[str, object]:
    provider_value = _required_compact_text(provider, field_name="provider", max_length=64).lower()
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    source_value = _optional_compact_text(source, max_length=120)
    billed_cost = _required_non_negative_float(provider_billed_cost, field_name="provider_billed_cost")
    tolerance = _required_non_negative_float(tolerance_cost, field_name="tolerance_cost")
    if isinstance(ledger_limit, bool) or ledger_limit < 1:
        raise ValueError("ledger_limit must be a positive integer")
    if billing_period_start.tzinfo is None:
        billing_period_start = billing_period_start.replace(tzinfo=timezone.utc)
    if billing_period_end.tzinfo is None:
        billing_period_end = billing_period_end.replace(tzinfo=timezone.utc)
    if billing_period_end <= billing_period_start:
        raise ValueError("billing_period_end must be after billing_period_start")

    reconciliation_key = _ai_provider_billing_reconciliation_key(
        provider=provider_value,
        currency=currency_value,
        billing_period_start=billing_period_start,
        billing_period_end=billing_period_end,
        provider_billed_cost=billed_cost,
        source=source_value,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_PROVIDER_BILLING_RECONCILIATION_RECORD_PROFILE,
            "record_status": "not_persisted_removed_ledger",
            "reconciliation_key_hash_prefix": hashlib.sha256(reconciliation_key.encode("utf-8")).hexdigest()[:16],
            "provider": provider_value,
            "currency": currency_value,
            "billing_period_start": billing_period_start.isoformat(),
            "billing_period_end": billing_period_end.isoformat(),
            "provider_billed_cost": billed_cost,
            "removed_tables": [
                "generated_ai_provider_billing_reconciliations",
                "generated_ai_call_quota_ledgers",
                "generated_ai_provider_price_versions",
            ],
            "removed_ledger_table_query": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }
    existing = (
        db.query(GeneratedAiProviderBillingReconciliation)
        .filter(GeneratedAiProviderBillingReconciliation.reconciliation_key == reconciliation_key)
        .first()
    )
    if existing is not None:
        return {
            "profile": AI_PROVIDER_BILLING_RECONCILIATION_RECORD_PROFILE,
            "record_status": "existing",
            "reconciliation": _serialize_ai_provider_billing_reconciliation(existing),
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }

    ledger_rows = (
        db.query(GeneratedAiCallQuotaLedger)
        .filter(GeneratedAiCallQuotaLedger.provider == provider_value)
        .filter(GeneratedAiCallQuotaLedger.created_at >= billing_period_start)
        .filter(GeneratedAiCallQuotaLedger.created_at < billing_period_end)
        .order_by(GeneratedAiCallQuotaLedger.created_at.desc())
        .limit(ledger_limit + 1)
        .all()
    )
    ledger_truncated = len(ledger_rows) > ledger_limit
    ledger_rows = ledger_rows[:ledger_limit]
    price_rows = (
        db.query(GeneratedAiProviderPriceVersion)
        .filter(GeneratedAiProviderPriceVersion.provider == provider_value)
        .filter(GeneratedAiProviderPriceVersion.currency == currency_value)
        .filter(GeneratedAiProviderPriceVersion.status == "active")
        .order_by(GeneratedAiProviderPriceVersion.effective_from.desc())
        .limit(100)
        .all()
    )
    estimated_cost = 0.0
    priced_count = 0
    missing_price_count = 0
    input_tokens = 0
    output_tokens = 0
    total_tokens = 0
    price_version_counts: Counter[str] = Counter()
    for ledger_row in ledger_rows:
        input_count = _non_negative_int(getattr(ledger_row, "input_tokens", 0))
        output_count = _non_negative_int(getattr(ledger_row, "output_tokens", 0))
        total_count = _non_negative_int(getattr(ledger_row, "total_tokens", 0)) or input_count + output_count
        input_tokens += input_count
        output_tokens += output_count
        total_tokens += total_count
        price_row = _select_ai_provider_price_version_for_ledger_row(ledger_row, price_rows)
        if price_row is None:
            missing_price_count += 1
            continue
        priced_count += 1
        price_version_counts[str(price_row.price_version)] += 1
        estimated_cost += (
            input_count * float(price_row.input_token_price_per_million)
            + output_count * float(price_row.output_token_price_per_million)
        ) / 1_000_000
    estimated_cost = round(estimated_cost, 6)
    cost_delta = round(billed_cost - estimated_cost, 6)
    cost_delta_ratio = round(cost_delta / billed_cost, 6) if billed_cost else None
    if missing_price_count:
        reconciliation_status = "missing_price_coverage"
    elif abs(cost_delta) <= tolerance:
        reconciliation_status = "matched"
    else:
        reconciliation_status = "mismatch"
    row = GeneratedAiProviderBillingReconciliation(
        reconciliation_key=reconciliation_key,
        provider=provider_value,
        currency=currency_value,
        billing_period_start=billing_period_start,
        billing_period_end=billing_period_end,
        provider_billed_cost=billed_cost,
        ledger_estimated_cost=estimated_cost,
        cost_delta=cost_delta,
        cost_delta_ratio=cost_delta_ratio,
        ledger_entry_count=len(ledger_rows),
        priced_ledger_entry_count=priced_count,
        missing_price_entry_count=missing_price_count,
        ledger_truncated=ledger_truncated,
        reconciliation_status=reconciliation_status,
        source=source_value,
        reconciliation_json={
            "profile": "openai-responses-generated-ai-provider-billing-reconciliation-entry-v1",
            "price_source": "generated_ai_provider_price_versions",
            "ledger_source": "generated_ai_call_quota_ledger",
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
            "price_version_counts": dict(price_version_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": AI_PROVIDER_BILLING_RECONCILIATION_RECORD_PROFILE,
        "record_status": "inserted",
        "reconciliation": _serialize_ai_provider_billing_reconciliation(row),
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
    }


def _ai_provider_billing_reconciliation_key(
    *,
    provider: str,
    currency: str,
    billing_period_start: datetime,
    billing_period_end: datetime,
    provider_billed_cost: float,
    source: str | None,
) -> str:
    payload = {
        "provider": provider,
        "currency": currency,
        "billing_period_start": billing_period_start.isoformat(),
        "billing_period_end": billing_period_end.isoformat(),
        "provider_billed_cost": round(float(provider_billed_cost), 6),
        "source": source,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"ai-provider-billing-reconciliation:{digest[:40]}"


def _select_ai_provider_price_version_for_ledger_row(
    ledger_row: GeneratedAiCallQuotaLedger,
    price_rows: list[GeneratedAiProviderPriceVersion],
) -> GeneratedAiProviderPriceVersion | None:
    ledger_model = getattr(ledger_row, "model", None)
    ledger_created_at = getattr(ledger_row, "created_at", None)
    if isinstance(ledger_created_at, datetime) and ledger_created_at.tzinfo is None:
        ledger_created_at = ledger_created_at.replace(tzinfo=timezone.utc)
    for price_row in price_rows:
        if price_row.model != ledger_model:
            continue
        effective_from = getattr(price_row, "effective_from", None)
        effective_to = getattr(price_row, "effective_to", None)
        if isinstance(effective_from, datetime) and effective_from.tzinfo is None:
            effective_from = effective_from.replace(tzinfo=timezone.utc)
        if isinstance(effective_to, datetime) and effective_to.tzinfo is None:
            effective_to = effective_to.replace(tzinfo=timezone.utc)
        if isinstance(ledger_created_at, datetime):
            if effective_from is not None and ledger_created_at < effective_from:
                continue
            if effective_to is not None and ledger_created_at >= effective_to:
                continue
        return price_row
    return None


def _record_ai_budget_approval(
    db: Session,
    *,
    budget_scope: str,
    token_budget: int = 0,
    cost_budget: float = 0.0,
    provider: str | None = None,
    model: str | None = None,
    currency: str = "USD",
    budget_period_start: datetime | None = None,
    budget_period_end: datetime | None = None,
    approval_status: str = "approved",
    requested_by: str | None = None,
    approved_by: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    budget_scope_value = _required_compact_text(budget_scope, field_name="budget_scope", max_length=80).lower()
    provider_value = _optional_compact_text(provider, max_length=64)
    provider_value = provider_value.lower() if provider_value is not None else None
    model_value = _optional_compact_text(model, max_length=120)
    currency_value = _required_compact_text(currency, field_name="currency", max_length=8).upper()
    approval_status_value = _required_compact_text(
        approval_status,
        field_name="approval_status",
        max_length=32,
    ).lower()
    source_value = _optional_compact_text(source, max_length=120)
    if isinstance(token_budget, bool) or not isinstance(token_budget, int) or token_budget < 0:
        raise ValueError("token_budget must be a non-negative integer")
    cost_budget_value = _required_non_negative_float(cost_budget, field_name="cost_budget")
    if token_budget == 0 and cost_budget_value == 0:
        raise ValueError("token_budget or cost_budget is required")
    if budget_period_start is not None and budget_period_start.tzinfo is None:
        budget_period_start = budget_period_start.replace(tzinfo=timezone.utc)
    if budget_period_end is not None and budget_period_end.tzinfo is None:
        budget_period_end = budget_period_end.replace(tzinfo=timezone.utc)
    if budget_period_start is not None and budget_period_end is not None and budget_period_end <= budget_period_start:
        raise ValueError("budget_period_end must be after budget_period_start")
    requested_by_hash_prefix = _optional_identity_hash_prefix(requested_by)
    approved_by_hash_prefix = _optional_identity_hash_prefix(approved_by)
    approval_key = _ai_budget_approval_key(
        budget_scope=budget_scope_value,
        provider=provider_value,
        model=model_value,
        currency=currency_value,
        budget_period_start=budget_period_start,
        budget_period_end=budget_period_end,
        token_budget=token_budget,
        cost_budget=cost_budget_value,
        approval_status=approval_status_value,
        requested_by_hash_prefix=requested_by_hash_prefix,
        approved_by_hash_prefix=approved_by_hash_prefix,
        source=source_value,
    )
    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_BUDGET_APPROVAL_RECORD_PROFILE,
            "record_status": "not_persisted_removed_ledger",
            "approval_key_hash_prefix": hashlib.sha256(approval_key.encode("utf-8")).hexdigest()[:16],
            "budget_scope": budget_scope_value,
            "provider": provider_value,
            "model": model_value,
            "currency": currency_value,
            "approval_status": approval_status_value,
            "removed_table": "generated_ai_budget_approvals",
            "removed_ledger_table_query": False,
            "requester_identity_returned": False,
            "approver_identity_returned": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }
    existing = (
        db.query(GeneratedAiBudgetApproval)
        .filter(GeneratedAiBudgetApproval.approval_key == approval_key)
        .first()
    )
    if existing is not None:
        return {
            "profile": AI_BUDGET_APPROVAL_RECORD_PROFILE,
            "record_status": "existing",
            "approval": _serialize_ai_budget_approval(existing),
            "requester_identity_returned": False,
            "approver_identity_returned": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        }
    row = GeneratedAiBudgetApproval(
        approval_key=approval_key,
        budget_scope=budget_scope_value,
        provider=provider_value,
        model=model_value,
        currency=currency_value,
        budget_period_start=budget_period_start,
        budget_period_end=budget_period_end,
        token_budget=token_budget,
        cost_budget=cost_budget_value,
        approval_status=approval_status_value,
        requested_by_hash_prefix=requested_by_hash_prefix,
        approved_by_hash_prefix=approved_by_hash_prefix,
        source=source_value,
        approval_json={
            "profile": "openai-responses-generated-ai-budget-approval-entry-v1",
            "budget_source": source_value,
            "operator_recorded": True,
            "requester_identity_returned": False,
            "approver_identity_returned": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
        },
    )
    db.add(row)
    db.commit()
    return {
        "profile": AI_BUDGET_APPROVAL_RECORD_PROFILE,
        "record_status": "inserted",
        "approval": _serialize_ai_budget_approval(row),
        "requester_identity_returned": False,
        "approver_identity_returned": False,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
    }


def _ai_budget_approval_profile(
    db: Session,
    *,
    limit: int,
    budget_scope: str | None = None,
    approval_status: str | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    budget_scope_value = _optional_compact_text(budget_scope, max_length=80)
    approval_status_value = _optional_compact_text(approval_status, max_length=32)
    if _is_sqlalchemy_session(db):
        return {
            "profile": AI_BUDGET_APPROVAL_PROFILE,
            "approval_source": "generated_ai_budget_approvals",
            "authoritative_budget_approval_ledger": False,
            "budget_scope_filter": budget_scope_value.lower() if budget_scope_value is not None else None,
            "approval_status_filter": approval_status_value.lower() if approval_status_value is not None else None,
            "approval_count": 0,
            "approved_count": 0,
            "pending_count": 0,
            "rejected_count": 0,
            "approval_status_counts": {"skipped_removed_ledger": 1},
            "approval_limit": limit,
            "approval_total_count_in_sample": 0,
            "approval_truncated": False,
            "approvals": [],
            "ledger_status": "skipped_removed_ledger",
            "removed_table": "generated_ai_budget_approvals",
            "removed_ledger_table_query": False,
            "requester_identity_returned": False,
            "approver_identity_returned": False,
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
            "api_key_returned": False,
            "limitations": [
                "removed_budget_approval_ledger_unavailable",
                "approval_metadata_only",
                "not_tenant_quota_enforcement",
                "not_distributed_counter",
                "not_provider_call_gate",
            ],
        }
    query = db.query(GeneratedAiBudgetApproval)
    if budget_scope_value is not None:
        query = query.filter(GeneratedAiBudgetApproval.budget_scope == budget_scope_value.lower())
    if approval_status_value is not None:
        query = query.filter(GeneratedAiBudgetApproval.approval_status == approval_status_value.lower())
    rows = query.order_by(GeneratedAiBudgetApproval.created_at.desc()).limit(limit + 1).all()
    truncated = len(rows) > limit
    rows = rows[:limit]
    status_counts: Counter[str] = Counter(str(getattr(row, "approval_status", "unknown") or "unknown") for row in rows)
    return {
        "profile": AI_BUDGET_APPROVAL_PROFILE,
        "approval_source": "generated_ai_budget_approvals",
        "authoritative_budget_approval_ledger": True,
        "budget_scope_filter": budget_scope_value.lower() if budget_scope_value is not None else None,
        "approval_status_filter": approval_status_value.lower() if approval_status_value is not None else None,
        "approval_count": len(rows),
        "approved_count": status_counts.get("approved", 0),
        "pending_count": status_counts.get("pending", 0),
        "rejected_count": status_counts.get("rejected", 0),
        "approval_status_counts": dict(status_counts.most_common(SCORECARD_PROFILE_ITEM_LIMIT)),
        "approval_limit": limit,
        "approval_total_count_in_sample": len(rows) + (1 if truncated else 0),
        "approval_truncated": truncated,
        "approvals": [_serialize_ai_budget_approval(row) for row in rows],
        "requester_identity_returned": False,
        "approver_identity_returned": False,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "bounded_budget_approval_sample",
            "approval_metadata_only",
            "not_tenant_quota_enforcement",
            "not_distributed_counter",
            "not_provider_call_gate",
        ],
    }


def _ai_budget_approval_key(
    *,
    budget_scope: str,
    provider: str | None,
    model: str | None,
    currency: str,
    budget_period_start: datetime | None,
    budget_period_end: datetime | None,
    token_budget: int,
    cost_budget: float,
    approval_status: str,
    requested_by_hash_prefix: str | None,
    approved_by_hash_prefix: str | None,
    source: str | None,
) -> str:
    payload = {
        "budget_scope": budget_scope,
        "provider": provider,
        "model": model,
        "currency": currency,
        "budget_period_start": budget_period_start.isoformat() if budget_period_start is not None else None,
        "budget_period_end": budget_period_end.isoformat() if budget_period_end is not None else None,
        "token_budget": token_budget,
        "cost_budget": round(float(cost_budget), 6),
        "approval_status": approval_status,
        "requested_by_hash_prefix": requested_by_hash_prefix,
        "approved_by_hash_prefix": approved_by_hash_prefix,
        "source": source,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"ai-budget-approval:{digest[:40]}"


def _optional_identity_hash_prefix(value: object) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("identity value must be a string")
    text = value.strip()
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _serialize_ai_budget_approval(row: GeneratedAiBudgetApproval) -> dict[str, object]:
    return {
        "profile": "openai-responses-generated-ai-budget-approval-row-v1",
        "approval_key_hash_prefix": hashlib.sha256(row.approval_key.encode("utf-8")).hexdigest()[:16],
        "budget_scope": row.budget_scope,
        "provider": row.provider,
        "model": row.model,
        "currency": row.currency,
        "budget_period_start": row.budget_period_start.isoformat() if row.budget_period_start else None,
        "budget_period_end": row.budget_period_end.isoformat() if row.budget_period_end else None,
        "token_budget": row.token_budget,
        "cost_budget": row.cost_budget,
        "approval_status": row.approval_status,
        "requested_by_hash_prefix": row.requested_by_hash_prefix,
        "approved_by_hash_prefix": row.approved_by_hash_prefix,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "requester_identity_returned": False,
        "approver_identity_returned": False,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "compact_budget_approval_only",
            "not_tenant_quota_enforcement",
            "not_distributed_counter",
            "not_provider_call_gate",
            "not_budget_payment_system",
        ],
    }


def _serialize_ai_provider_billing_reconciliation(
    row: GeneratedAiProviderBillingReconciliation,
) -> dict[str, object]:
    reconciliation_json = row.reconciliation_json if isinstance(row.reconciliation_json, dict) else {}
    return {
        "profile": "openai-responses-generated-ai-provider-billing-reconciliation-row-v1",
        "reconciliation_key_hash_prefix": hashlib.sha256(row.reconciliation_key.encode("utf-8")).hexdigest()[:16],
        "provider": row.provider,
        "currency": row.currency,
        "billing_period_start": row.billing_period_start.isoformat() if row.billing_period_start else None,
        "billing_period_end": row.billing_period_end.isoformat() if row.billing_period_end else None,
        "provider_billed_cost": row.provider_billed_cost,
        "ledger_estimated_cost": row.ledger_estimated_cost,
        "cost_delta": row.cost_delta,
        "cost_delta_ratio": row.cost_delta_ratio,
        "ledger_entry_count": row.ledger_entry_count,
        "priced_ledger_entry_count": row.priced_ledger_entry_count,
        "missing_price_entry_count": row.missing_price_entry_count,
        "ledger_truncated": row.ledger_truncated,
        "reconciliation_status": row.reconciliation_status,
        "input_tokens": _non_negative_int(reconciliation_json.get("input_tokens")),
        "output_tokens": _non_negative_int(reconciliation_json.get("output_tokens")),
        "total_tokens": _non_negative_int(reconciliation_json.get("total_tokens")),
        "price_version_counts": reconciliation_json.get("price_version_counts") if isinstance(reconciliation_json.get("price_version_counts"), dict) else {},
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "provider_billing_summary_only",
            "compact_quota_ledger_only",
            "operator_recorded_price_versions",
            "not_provider_invoice_line_item_ingest",
            "not_automatic_provider_price_sync",
        ],
    }


def _serialize_ai_provider_price_version(row: GeneratedAiProviderPriceVersion) -> dict[str, object]:
    return {
        "profile": "openai-responses-generated-ai-provider-price-version-row-v1",
        "price_version_key_hash_prefix": hashlib.sha256(row.price_version_key.encode("utf-8")).hexdigest()[:16],
        "provider": row.provider,
        "model": row.model,
        "price_version": row.price_version,
        "currency": row.currency,
        "input_token_price_per_million": row.input_token_price_per_million,
        "output_token_price_per_million": row.output_token_price_per_million,
        "effective_from": row.effective_from.isoformat() if row.effective_from else None,
        "effective_to": row.effective_to.isoformat() if row.effective_to else None,
        "status": row.status,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "provider_billing_reconciled": False,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "api_key_returned": False,
    }


def _required_compact_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} is required")
    if len(text) > max_length:
        raise ValueError(f"{field_name} must be {max_length} characters or fewer")
    if any(char.isspace() for char in text):
        raise ValueError(f"{field_name} must not contain whitespace")
    return text


def _optional_compact_text(value: object, *, max_length: int) -> str | None:
    if value in (None, ""):
        return None
    return _required_compact_text(value, field_name="value", max_length=max_length)


def _required_hash_prefix(value: object, *, field_name: str) -> str:
    text = _required_compact_text(value, field_name=field_name, max_length=32).lower()
    if len(text) < 8 or any(char not in "0123456789abcdef" for char in text):
        raise ValueError(f"{field_name} must be a hex hash prefix")
    return text


def _optional_hash_prefix(value: object, *, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    return _required_hash_prefix(value, field_name=field_name)


def _required_learning_snapshot_manifest_status(value: object) -> str:
    status = _required_compact_text(value, field_name="manifest_status", max_length=32).lower()
    if status not in {"recorded", "ready", "superseded", "failed"}:
        raise ValueError("manifest_status must be one of failed, ready, recorded, superseded")
    return status


def _optional_learning_snapshot_manifest_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_snapshot_manifest_status(value)


def _required_learning_snapshot_export_kind(value: object) -> str:
    export_kind = _required_compact_text(value, field_name="export_kind", max_length=64).lower()
    if export_kind not in {"compact_learning_rows", "holdout_learning_rows"}:
        raise ValueError("export_kind must be one of compact_learning_rows, holdout_learning_rows")
    return export_kind


def _required_learning_snapshot_export_status(value: object) -> str:
    status = _required_compact_text(value, field_name="export_status", max_length=32).lower()
    if status not in {"pending", "claimed", "completed", "failed", "superseded"}:
        raise ValueError("export_status must be one of claimed, completed, failed, pending, superseded")
    return status


def _required_learning_snapshot_export_result_status(value: object) -> str:
    status = _required_compact_text(value, field_name="result_status", max_length=32).lower()
    if status not in {"completed", "failed", "partial"}:
        raise ValueError("result_status must be one of completed, failed, partial")
    return status


def _optional_learning_snapshot_export_result_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_snapshot_export_result_status(value)


def _required_learning_snapshot_export_completion_status(value: object) -> str:
    status = _required_compact_text(value, field_name="completion_status", max_length=32).lower()
    if status not in {"completed", "failed"}:
        raise ValueError("completion_status must be one of completed, failed")
    return status


def _required_learning_snapshot_export_worker_stage(value: object) -> str:
    stage = _required_compact_text(value, field_name="worker_stage", max_length=64).lower()
    if stage not in {"claimed", "exporting", "writing_manifest", "verifying", "completing"}:
        raise ValueError("worker_stage must be one of claimed, completing, exporting, verifying, writing_manifest")
    return stage


def _optional_learning_snapshot_export_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_snapshot_export_status(value)


def _optional_learning_sample_id(value: object, *, field_name: str) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _required_learning_sample_split(value: object) -> str:
    split = _required_compact_text(value, field_name="split", max_length=32).lower()
    if split not in {"train", "holdout"}:
        raise ValueError("split must be one of holdout, train")
    return split


def _optional_learning_sample_split(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_sample_split(value)


def _required_learning_sample_label_kind(value: object) -> str:
    kind = _required_compact_text(value, field_name="label_kind", max_length=64).lower()
    allowed = {
        "acceptance",
        "failure_reason",
        "field_quality",
        "selector_quality",
        "topic_relevance",
        "usefulness",
    }
    if kind not in allowed:
        raise ValueError("label_kind must be one of acceptance, failure_reason, field_quality, selector_quality, topic_relevance, usefulness")
    return kind


def _optional_learning_sample_label_kind(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_sample_label_kind(value)


def _required_learning_sample_label_value(value: object) -> str:
    label_value = _required_compact_text(value, field_name="label_value", max_length=64).lower()
    allowed = {
        "accepted",
        "bad_template_noise",
        "duplicate",
        "failed",
        "high",
        "irrelevant",
        "low",
        "medium",
        "needs_review",
        "partial",
        "passed",
        "rejected",
        "relevant",
        "selector_drift",
        "useful",
        "not_useful",
    }
    if label_value not in allowed:
        raise ValueError(
            "label_value must be a supported low-cardinality label"
        )
    return label_value


def _required_learning_sample_label_status(value: object) -> str:
    status = _required_compact_text(value, field_name="label_status", max_length=32).lower()
    if status not in {"recorded", "superseded", "rejected"}:
        raise ValueError("label_status must be one of recorded, rejected, superseded")
    return status


def _optional_learning_sample_label_status(value: object) -> str | None:
    if value in (None, ""):
        return None
    return _required_learning_sample_label_status(value)


def _optional_learning_confidence_bucket(value: object) -> str | None:
    if value in (None, ""):
        return None
    bucket = _required_compact_text(value, field_name="confidence_bucket", max_length=32).lower()
    if bucket not in {"low", "medium", "high", "unknown"}:
        raise ValueError("confidence_bucket must be one of high, low, medium, unknown")
    return bucket


def _sanitize_learning_sample_label_metadata(value: object) -> dict[str, object]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("label_metadata must be an object")
    allowed: dict[str, object] = {}
    for key, raw_value in value.items():
        if not isinstance(key, str):
            continue
        normalized_key = key.strip().lower()
        if normalized_key not in {
            "label_reason",
            "quality_bucket",
            "review_queue",
            "source_profile",
            "training_use",
        }:
            continue
        if isinstance(raw_value, bool):
            allowed[normalized_key] = raw_value
        elif isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            allowed[normalized_key] = raw_value
        elif isinstance(raw_value, str):
            allowed[normalized_key] = _required_compact_text(
                raw_value,
                field_name=normalized_key,
                max_length=120,
            ).lower()
    return allowed


def _sanitize_learning_snapshot_manifest_metadata(value: object) -> dict[str, object]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("manifest_metadata must be an object")
    allowed: dict[str, object] = {}
    for key, raw_value in value.items():
        if not isinstance(key, str):
            continue
        normalized_key = key.strip().lower()
        if normalized_key not in {
            "export_job_id",
            "lineage_run_id",
            "review_batch",
            "schema_digest_prefix",
            "source_profile",
        }:
            continue
        if isinstance(raw_value, bool):
            allowed[normalized_key] = raw_value
        elif isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
            allowed[normalized_key] = raw_value
        elif isinstance(raw_value, str):
            text = _required_compact_text(raw_value, field_name=normalized_key, max_length=160)
            allowed[normalized_key] = text.lower()
    return allowed


def _required_non_negative_float(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a non-negative number")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise ValueError(f"{field_name} must be a non-negative number")
    return parsed


def _ai_call_quota_entry_key(*, run_id: int, stage: str, ai_call: dict[str, object]) -> str:
    payload = {
        "run_id": run_id,
        "stage": stage,
        "model": _optional_str(ai_call.get("model")),
        "prompt_key": _optional_str(ai_call.get("prompt_key")),
        "prompt_version": _optional_str(ai_call.get("prompt_version")),
        "prompt_schema_name": _optional_str(ai_call.get("prompt_schema_name")),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
    return f"ai-call-quota:{digest[:40]}"


def _nested_profile(payload: dict[str, object], key: str) -> str | None:
    nested = payload.get(key)
    if not isinstance(nested, dict):
        return None
    return _optional_str(nested.get("profile"))


def _serialize_ai_call_quota_ledger_row(row: GeneratedAiCallQuotaLedger) -> dict[str, object]:
    return {
        "profile": "openai-responses-generated-ai-call-quota-ledger-row-v1",
        "quota_entry_key_hash_prefix": hashlib.sha256(row.quota_entry_key.encode("utf-8")).hexdigest()[:16],
        "run_id": row.run_id,
        "stage": row.stage,
        "provider": row.provider,
        "model": row.model,
        "prompt_key": row.prompt_key,
        "prompt_version": row.prompt_version,
        "prompt_schema_name": row.prompt_schema_name,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "total_tokens": row.total_tokens,
        "attempt_count": row.attempt_count,
        "duration_ms": row.duration_ms,
        "cache_hit": row.cache_hit,
        "provider_call_skipped": row.provider_call_skipped,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
    }


def _iter_run_ai_calls(row: GeneratedScriptRun):
    profile = getattr(row, "profile_json", None)
    if isinstance(profile, dict):
        ai_call = profile.get("ai_call")
        if _is_ai_call_usage(ai_call):
            yield "profile", ai_call
    generation = getattr(row, "generation_json", None)
    if isinstance(generation, dict):
        ai_call = generation.get("ai_call")
        if _is_ai_call_usage(ai_call):
            yield "generation", ai_call
    sample_summaries = getattr(row, "sample_summaries_json", None)
    if isinstance(sample_summaries, list):
        for summary in sample_summaries:
            if not isinstance(summary, dict):
                continue
            ai_call = summary.get("ai_call")
            if _is_ai_call_usage(ai_call):
                yield "sample_summary", ai_call


def _is_ai_call_usage(value: object) -> bool:
    return isinstance(value, dict) and value.get("profile") == "openai-responses-ai-call-usage-v1"


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _add_ai_call_profile(profiles: dict[str, dict[str, int]], key: str | None, total_tokens: int) -> None:
    if key is None:
        return
    profile = profiles.setdefault(key, {"call_count": 0, "total_tokens": 0})
    profile["call_count"] += 1
    profile["total_tokens"] += total_tokens


def _ai_call_profile_items(profiles: dict[str, dict[str, int]], *, label: str) -> list[dict[str, object]]:
    return [
        {
            label: key,
            "call_count": values["call_count"],
            "total_tokens": values["total_tokens"],
        }
        for key, values in sorted(profiles.items())
    ]


def _repair_readiness_scorecard(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    profiled_run_count = 0
    needs_repair_run_count = 0
    passed_run_count = 0
    reask_candidate_count = 0
    repair_target_count = 0
    save_policy_repair_directive_count = 0
    storage_policy_repair_directive_count = 0
    near_duplicate_storage_skip_candidate_count = 0
    near_duplicate_storage_skip_cluster_count = 0
    failed_quality_metric_count = 0
    failed_schema_field_count = 0
    runtime_failure_count = 0
    confidence_failure_count = 0
    provenance_failure_count = 0
    failed_quality_metric_counts: dict[str, int] = {}
    failed_quality_metric_total_count_lower_bound = 0
    failed_quality_metric_profile_input_truncated = False
    failed_schema_field_counts: dict[str, int] = {}
    failed_schema_field_total_count_lower_bound = 0
    failed_schema_field_profile_input_truncated = False
    runtime_failure_counts: dict[str, int] = {}
    repair_target_counts: dict[str, int] = {}
    repair_target_total_count_lower_bound = 0
    repair_target_profile_input_truncated = False
    save_policy_repair_directive_counts: dict[str, int] = {}
    storage_policy_repair_directive_counts: dict[str, dict[str, int]] = {}
    repair_attempted_run_count = 0
    generated_spec_repair_attempt_count = 0
    evaluation_repair_attempt_count = 0
    evaluation_repair_cycle_count = 0
    total_repair_attempt_count = 0
    repair_attempt_source_attempt_counts: dict[str, int] = {}
    repair_attempt_source_run_counts: dict[str, int] = {}

    for run_summary in run_summaries:
        repair_attempt_summary = run_summary.get("repair_attempt_summary")
        if isinstance(repair_attempt_summary, dict):
            run_total_repair_attempt_count = (
                _int_summary_value(repair_attempt_summary.get("total_repair_attempt_count")) or 0
            )
            run_evaluation_repair_cycle_count = (
                _int_summary_value(repair_attempt_summary.get("evaluation_repair_cycle_count")) or 0
            )
            if run_total_repair_attempt_count > 0 or run_evaluation_repair_cycle_count > 0:
                repair_attempted_run_count += 1
            generated_spec_repair_attempt_count += (
                _int_summary_value(repair_attempt_summary.get("generation_repair_attempt_count")) or 0
            )
            evaluation_repair_attempt_count += (
                _int_summary_value(repair_attempt_summary.get("evaluation_repair_attempt_count")) or 0
            )
            evaluation_repair_cycle_count += run_evaluation_repair_cycle_count
            total_repair_attempt_count += run_total_repair_attempt_count
            source_counts = repair_attempt_summary.get("repair_attempt_source_counts")
            if isinstance(source_counts, dict):
                run_sources: set[str] = set()
                for source, count_value in source_counts.items():
                    source_text = _optional_str(source)
                    count = _int_summary_value(count_value)
                    if source_text is None or count is None or count <= 0:
                        continue
                    repair_attempt_source_attempt_counts[source_text] = (
                        repair_attempt_source_attempt_counts.get(source_text, 0) + count
                    )
                    run_sources.add(source_text)
                for source_text in run_sources:
                    repair_attempt_source_run_counts[source_text] = (
                        repair_attempt_source_run_counts.get(source_text, 0) + 1
                    )

        summary = run_summary.get("validation_outcome_summary")
        runtime_summary = run_summary.get("runtime_failure_summary")
        saved_summary = run_summary.get("saved_information_summary")
        has_validation_summary = isinstance(summary, dict)
        has_runtime_summary = isinstance(runtime_summary, dict)
        has_saved_summary = isinstance(saved_summary, dict)
        if not has_validation_summary and not has_runtime_summary and not has_saved_summary:
            continue
        profiled_run_count += 1
        run_needs_repair = False
        run_passed_validation = False

        if has_validation_summary:
            quality_gate_status = _optional_str(summary.get("quality_gate_status"))
            if quality_gate_status == "needs_repair":
                run_needs_repair = True
            elif quality_gate_status == "passed":
                run_passed_validation = True
            confidence_failure_count += _int_summary_value(summary.get("confidence_failure_count")) or 0
            provenance_failure_count += _int_summary_value(summary.get("provenance_failure_count")) or 0

            failed_quality_metrics = summary.get("failed_quality_metrics")
            failed_schema_fields = summary.get("failed_schema_fields")
            repair_targets = summary.get("repair_targets")
            save_policy_repair_directives = _save_policy_repair_directives_from_quality_metrics(failed_quality_metrics)
            failed_quality_metric_count += (
                _int_summary_value(summary.get("failed_quality_metric_total_count"))
                or _profile_value_count(failed_quality_metrics)
            )
            failed_schema_field_count += (
                _int_summary_value(summary.get("failed_schema_field_total_count"))
                or _profile_value_count(failed_schema_fields)
            )
            repair_target_count += (
                _int_summary_value(summary.get("repair_target_total_count"))
                or _profile_value_count(repair_targets)
            )
            save_policy_repair_directive_count += len(save_policy_repair_directives)
            _increment_profile_counter_for_each(failed_quality_metric_counts, failed_quality_metrics)
            failed_quality_metric_total_count = _int_summary_value(summary.get("failed_quality_metric_total_count"))
            if failed_quality_metric_total_count is not None:
                failed_quality_metric_total_count_lower_bound = max(
                    failed_quality_metric_total_count_lower_bound,
                    failed_quality_metric_total_count,
                )
            if summary.get("failed_quality_metric_truncated") is True:
                failed_quality_metric_profile_input_truncated = True
            _increment_profile_counter_for_each(failed_schema_field_counts, failed_schema_fields)
            failed_schema_field_total_count = _int_summary_value(summary.get("failed_schema_field_total_count"))
            if failed_schema_field_total_count is not None:
                failed_schema_field_total_count_lower_bound = max(
                    failed_schema_field_total_count_lower_bound,
                    failed_schema_field_total_count,
                )
            if summary.get("failed_schema_field_truncated") is True:
                failed_schema_field_profile_input_truncated = True
            _increment_profile_counter_for_each(repair_target_counts, repair_targets)
            repair_target_total_count = _int_summary_value(summary.get("repair_target_total_count"))
            if repair_target_total_count is not None:
                repair_target_total_count_lower_bound = max(
                    repair_target_total_count_lower_bound,
                    repair_target_total_count,
                )
            if summary.get("repair_target_truncated") is True:
                repair_target_profile_input_truncated = True
            for directive in save_policy_repair_directives:
                _increment_profile_counter(save_policy_repair_directive_counts, directive)

        if has_runtime_summary:
            runtime_failed_trials = _int_summary_value(runtime_summary.get("failed_trial_count")) or 0
            if runtime_failed_trials > 0:
                run_needs_repair = True
                runtime_failure_count += runtime_failed_trials
                for profile in runtime_summary.get("error_kind_profiles", []):
                    if not isinstance(profile, dict):
                        continue
                    error_kind = _optional_str(profile.get("error_kind"))
                    count = _int_summary_value(profile.get("run_count")) or 0
                    if error_kind is None or count <= 0:
                        continue
                    runtime_failure_counts[error_kind] = runtime_failure_counts.get(error_kind, 0) + count

        if has_saved_summary:
            advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
            if isinstance(advisory, dict):
                candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
                cluster_count = _int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0
                if candidate_count > 0:
                    run_needs_repair = True
                    storage_policy_repair_directive_count += 1
                    near_duplicate_storage_skip_candidate_count += candidate_count
                    near_duplicate_storage_skip_cluster_count += cluster_count
                    directive = "near_duplicate_storage_skip_pressure"
                    profile = storage_policy_repair_directive_counts.setdefault(
                        directive,
                        {"run_count": 0, "candidate_count": 0, "cluster_count": 0},
                    )
                    profile["run_count"] += 1
                    profile["candidate_count"] += candidate_count
                    profile["cluster_count"] += cluster_count

        if run_needs_repair:
            needs_repair_run_count += 1
            reask_candidate_count += 1
        elif run_passed_validation:
            passed_run_count += 1

    input_run_count = len(run_summaries)
    failed_quality_metric_profiles = _profile_counter_items(
        failed_quality_metric_counts,
        label="metric",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_quality_metric_profile_total_count = max(
        len(failed_quality_metric_counts),
        failed_quality_metric_total_count_lower_bound,
    )
    failed_quality_metric_profile_truncated = (
        failed_quality_metric_profile_input_truncated
        or len(failed_quality_metric_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    failed_schema_field_profiles = _profile_counter_items(
        failed_schema_field_counts,
        label="field",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    failed_schema_field_profile_total_count = max(
        len(failed_schema_field_counts),
        failed_schema_field_total_count_lower_bound,
    )
    failed_schema_field_profile_truncated = (
        failed_schema_field_profile_input_truncated
        or len(failed_schema_field_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    runtime_failure_profiles = _profile_counter_items(
        runtime_failure_counts,
        label="error_kind",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    repair_target_profiles = _profile_counter_items(
        repair_target_counts,
        label="target",
    )[:SCORECARD_PROFILE_ITEM_LIMIT]
    repair_target_profile_total_count = max(
        len(repair_target_counts),
        repair_target_total_count_lower_bound,
    )
    repair_target_profile_truncated = (
        repair_target_profile_input_truncated
        or len(repair_target_counts) > SCORECARD_PROFILE_ITEM_LIMIT
    )
    save_policy_repair_directive_profiles = _profile_counter_items(
        save_policy_repair_directive_counts,
        label="directive",
    )
    save_policy_repair_directive_profile_preview = save_policy_repair_directive_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    storage_policy_repair_directive_profiles = [
        {
            "directive": directive,
            "run_count": values["run_count"],
            "candidate_count": values["candidate_count"],
            "cluster_count": values["cluster_count"],
        }
        for directive, values in sorted(storage_policy_repair_directive_counts.items())
    ]
    storage_policy_repair_directive_profile_preview = storage_policy_repair_directive_profiles[
        :SCORECARD_PROFILE_ITEM_LIMIT
    ]
    repair_attempt_source_profiles = _repair_attempt_source_profiles(
        repair_attempt_source_attempt_counts,
        repair_attempt_source_run_counts,
    )
    repair_attempt_source_profile_preview = repair_attempt_source_profiles[:SCORECARD_PROFILE_ITEM_LIMIT]
    return {
        "profile": REPAIR_READINESS_SCORECARD_PROFILE,
        "source": "generated_script_runs.validation_runtime_and_repair_attempt_summaries",
        "input_run_count": input_run_count,
        "profiled_run_count": profiled_run_count,
        "unprofiled_run_count": input_run_count - profiled_run_count,
        "needs_repair_run_count": needs_repair_run_count,
        "passed_run_count": passed_run_count,
        "reask_candidate_count": reask_candidate_count,
        "repair_target_count": repair_target_count,
        "save_policy_repair_directive_count": save_policy_repair_directive_count,
        "storage_policy_repair_directive_count": storage_policy_repair_directive_count,
        "near_duplicate_storage_skip_candidate_count": near_duplicate_storage_skip_candidate_count,
        "near_duplicate_storage_skip_cluster_count": near_duplicate_storage_skip_cluster_count,
        "failed_quality_metric_count": failed_quality_metric_count,
        "failed_schema_field_count": failed_schema_field_count,
        "runtime_failure_count": runtime_failure_count,
        "confidence_failure_count": confidence_failure_count,
        "provenance_failure_count": provenance_failure_count,
        "repair_attempted_run_count": repair_attempted_run_count,
        "generated_spec_repair_attempt_count": generated_spec_repair_attempt_count,
        "evaluation_repair_attempt_count": evaluation_repair_attempt_count,
        "evaluation_repair_cycle_count": evaluation_repair_cycle_count,
        "total_repair_attempt_count": total_repair_attempt_count,
        "repair_attempt_source_counts": dict(sorted(repair_attempt_source_attempt_counts.items())),
        "failed_quality_metric_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_quality_metric_profile_count": len(failed_quality_metric_profiles),
        "failed_quality_metric_profile_total_count": failed_quality_metric_profile_total_count,
        "failed_quality_metric_profile_truncated": failed_quality_metric_profile_truncated,
        "failed_quality_metric_profiles": failed_quality_metric_profiles,
        "failed_schema_field_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "failed_schema_field_profile_count": len(failed_schema_field_profiles),
        "failed_schema_field_profile_total_count": failed_schema_field_profile_total_count,
        "failed_schema_field_profile_truncated": failed_schema_field_profile_truncated,
        "failed_schema_field_profiles": failed_schema_field_profiles,
        "runtime_failure_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "runtime_failure_profile_count": len(runtime_failure_profiles),
        "runtime_failure_profile_total_count": len(runtime_failure_counts),
        "runtime_failure_profile_truncated": len(runtime_failure_counts) > SCORECARD_PROFILE_ITEM_LIMIT,
        "runtime_failure_profiles": runtime_failure_profiles,
        "repair_target_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_target_profile_count": len(repair_target_profiles),
        "repair_target_profile_total_count": repair_target_profile_total_count,
        "repair_target_profile_truncated": repair_target_profile_truncated,
        "repair_target_profiles": repair_target_profiles,
        "save_policy_repair_directive_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "save_policy_repair_directive_profile_count": len(save_policy_repair_directive_profile_preview),
        "save_policy_repair_directive_profile_total_count": len(save_policy_repair_directive_profiles),
        "save_policy_repair_directive_profile_truncated": (
            len(save_policy_repair_directive_profiles) > SCORECARD_PROFILE_ITEM_LIMIT
        ),
        "save_policy_repair_directive_profiles": save_policy_repair_directive_profile_preview,
        "storage_policy_repair_directive_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "storage_policy_repair_directive_profile_count": len(storage_policy_repair_directive_profile_preview),
        "storage_policy_repair_directive_profile_total_count": len(storage_policy_repair_directive_profiles),
        "storage_policy_repair_directive_profile_truncated": (
            len(storage_policy_repair_directive_profiles) > SCORECARD_PROFILE_ITEM_LIMIT
        ),
        "storage_policy_repair_directive_profiles": storage_policy_repair_directive_profile_preview,
        "repair_attempt_source_profile_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_attempt_source_profile_count": len(repair_attempt_source_profile_preview),
        "repair_attempt_source_profile_total_count": len(repair_attempt_source_profiles),
        "repair_attempt_source_profile_truncated": len(repair_attempt_source_profiles) > SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_attempt_source_profiles": repair_attempt_source_profile_preview,
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_runtime_repair_execution",
            "not_auto_script_promotion",
            "not_raw_repair_attempt_store",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "raw_text_not_returned",
        ],
    }


def _repair_attempt_source_profiles(
    attempt_counts: dict[str, int],
    run_counts: dict[str, int],
) -> list[dict[str, object]]:
    return [
        {
            "source": source,
            "run_count": run_counts.get(source, 0),
            "attempt_count": attempt_counts[source],
        }
        for source in sorted(attempt_counts)
    ]


def _save_policy_repair_directives_from_quality_metrics(metrics: object) -> list[str]:
    if not isinstance(metrics, list):
        return []
    directives: set[str] = set()
    for metric in metrics:
        metric_text = _optional_str(metric)
        if metric_text == "max_template_noise_ratio":
            directives.add("reduce_template_noise")
        elif metric_text in {"require_probably_readable", "min_readability_score", "expected_useful_text_digest"}:
            directives.add("preserve_reader_main_content")
    return sorted(directives)


def _save_policy_repair_instruction_kind(name: str) -> str:
    if name == "reduce_template_noise":
        return "tighten_save_policy_template_noise"
    if name == "preserve_reader_main_content":
        return "improve_save_policy_content_selection"
    return "repair_save_policy"


def _runtime_failure_instruction_kind(name: str) -> str:
    if name in {"TimeoutError", "timeout", "Timeout"}:
        return "stabilize_runtime_timeout"
    return "repair_runtime_execution"


def _generated_repair_candidate_run_ids(run_summaries: list[dict[str, object]]) -> tuple[set[int], set[int]]:
    candidate_run_ids: set[int] = set()
    selector_drift_run_ids: set[int] = set()
    for run_summary in run_summaries:
        run_id = _int_summary_value(run_summary.get("id"))
        if run_id is None:
            continue
        validation_summary = run_summary.get("validation_outcome_summary")
        if isinstance(validation_summary, dict) and validation_summary.get("quality_gate_status") == "needs_repair":
            candidate_run_ids.add(run_id)
        runtime_summary = run_summary.get("runtime_failure_summary")
        if isinstance(runtime_summary, dict) and (_int_summary_value(runtime_summary.get("failed_trial_count")) or 0) > 0:
            candidate_run_ids.add(run_id)
        saved_summary = run_summary.get("saved_information_summary")
        if isinstance(saved_summary, dict):
            advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
            if isinstance(advisory, dict) and (
                _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
            ) > 0:
                candidate_run_ids.add(run_id)
        selector_summary = run_summary.get("selector_relocation_summary")
        if isinstance(selector_summary, dict):
            decision_counts = selector_summary.get("decision_counts")
            if isinstance(decision_counts, dict):
                selector_drift_decision_count = (
                    (_int_summary_value(decision_counts.get("needs_review")) or 0)
                    + (_int_summary_value(decision_counts.get("rejected")) or 0)
                )
                if selector_drift_decision_count > 0:
                    selector_drift_run_ids.add(run_id)
                    candidate_run_ids.add(run_id)
    return candidate_run_ids, selector_drift_run_ids


def _generated_repair_plan(run_summaries: list[dict[str, object]]) -> dict[str, object]:
    scorecard = _repair_readiness_scorecard(run_summaries)
    selector_scorecard = _selector_drift_scorecard(run_summaries)
    repair_candidate_run_ids, selector_drift_run_ids = _generated_repair_candidate_run_ids(run_summaries)
    repair_batches: list[dict[str, object]] = []
    near_duplicate_storage_skip_pressure_run_count = 0
    for run_summary in run_summaries:
        saved_summary = run_summary.get("saved_information_summary")
        if not isinstance(saved_summary, dict):
            continue
        advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
        if not isinstance(advisory, dict):
            continue
        candidate_count = _int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0
        if candidate_count > 0:
            near_duplicate_storage_skip_pressure_run_count += 1
    for profile in scorecard.get("failed_quality_metric_profiles", []):
        if not isinstance(profile, dict):
            continue
        name = _optional_str(profile.get("metric"))
        if name is None:
            continue
        repair_batches.append(
            {
                "batch_type": "quality_metric",
                "name": name,
                "run_count": _int_summary_value(profile.get("run_count")) or 0,
                "instruction_kind": _repair_instruction_kind("quality_metric", name),
            }
        )
    for profile in scorecard.get("save_policy_repair_directive_profiles", []):
        if not isinstance(profile, dict):
            continue
        name = _optional_str(profile.get("directive"))
        if name is None:
            continue
        repair_batches.append(
            {
                "batch_type": "save_policy",
                "name": name,
                "run_count": _int_summary_value(profile.get("run_count")) or 0,
                "instruction_kind": _save_policy_repair_instruction_kind(name),
            }
        )
    for profile in scorecard.get("runtime_failure_profiles", []):
        if not isinstance(profile, dict):
            continue
        name = _optional_str(profile.get("error_kind"))
        if name is None:
            continue
        repair_batches.append(
            {
                "batch_type": "runtime_failure",
                "name": name,
                "run_count": _int_summary_value(profile.get("run_count")) or 0,
                "instruction_kind": _runtime_failure_instruction_kind(name),
            }
        )
    for profile in scorecard.get("failed_schema_field_profiles", []):
        if not isinstance(profile, dict):
            continue
        name = _optional_str(profile.get("field"))
        if name is None:
            continue
        repair_batches.append(
            {
                "batch_type": "schema_field",
                "name": name,
                "run_count": _int_summary_value(profile.get("run_count")) or 0,
                "instruction_kind": "repair_field_extraction",
            }
        )
    for profile in scorecard.get("repair_target_profiles", []):
        if not isinstance(profile, dict):
            continue
        name = _optional_str(profile.get("target"))
        if name is None:
            continue
        repair_batches.append(
            {
                "batch_type": "repair_target",
                "name": name,
                "run_count": _int_summary_value(profile.get("run_count")) or 0,
                "instruction_kind": "repair_target",
            }
        )
    if near_duplicate_storage_skip_pressure_run_count:
        repair_batches.append(
            {
                "batch_type": "storage_policy",
                "name": "near_duplicate_storage_skip_pressure",
                "run_count": near_duplicate_storage_skip_pressure_run_count,
                "instruction_kind": "tighten_near_duplicate_storage_skip_policy",
            }
        )
    selector_drift_decision_count = (
        (_int_summary_value(selector_scorecard.get("needs_review_count")) or 0)
        + (_int_summary_value(selector_scorecard.get("rejected_count")) or 0)
    )
    if selector_drift_decision_count:
        for profile in selector_scorecard.get("field_profiles", []):
            if not isinstance(profile, dict):
                continue
            name = _optional_str(profile.get("field"))
            evidence_count = _int_summary_value(profile.get("relocation_evidence_count")) or 0
            if name is None or evidence_count <= 0:
                continue
            repair_batches.append(
                {
                    "batch_type": "selector_drift",
                    "name": name,
                    "run_count": _int_summary_value(profile.get("relocation_run_count")) or 0,
                    "instruction_kind": "repair_selector_artifact",
                }
            )

    repair_batches.sort(key=lambda item: (str(item["batch_type"]), -int(item["run_count"]), str(item["name"])))
    batch_type_order = {
        "quality_metric": 0,
        "save_policy": 1,
        "selector_drift": 2,
        "storage_policy": 3,
        "runtime_failure": 4,
        "schema_field": 5,
        "repair_target": 6,
    }
    repair_batches.sort(key=lambda item: (batch_type_order.get(str(item["batch_type"]), 99), -int(item["run_count"]), str(item["name"])))
    for index, batch in enumerate(repair_batches, start=1):
        batch["priority"] = index
    repair_batch_total_count = len(repair_batches)
    repair_batch_preview = repair_batches[:SCORECARD_PROFILE_ITEM_LIMIT]

    scorecard_reask_candidate_count = _int_summary_value(scorecard.get("reask_candidate_count")) or 0
    reask_candidate_count = (
        len(repair_candidate_run_ids)
        if repair_candidate_run_ids
        else max(scorecard_reask_candidate_count, _int_summary_value(selector_scorecard.get("relocation_run_count")) or 0)
    )
    profiled_run_count = _int_summary_value(scorecard.get("profiled_run_count")) or 0
    if reask_candidate_count:
        plan_status = "ready"
    elif profiled_run_count:
        plan_status = "no_reask_candidates"
    else:
        plan_status = "insufficient_evidence"
    limitations = [
        "compact_plan_only",
        "recent_runs_only",
        "not_raw_validation_store",
        "not_prompt_retry",
        "not_auto_runtime_repair_execution",
        "not_auto_script_promotion",
        "raw_urls_not_returned",
        "raw_field_values_not_returned",
        "not_storage_skip_decision",
        "not_payload_delete_decision",
        "raw_text_not_returned",
    ]
    if selector_drift_run_ids:
        limitations.extend(
            [
                "not_selector_relocation_runtime",
                "not_auto_selector_promotion",
                "raw_selectors_not_returned",
                "raw_dom_not_returned",
            ]
        )
    return {
        "profile": GENERATED_REPAIR_PLAN_PROFILE,
        "source": "generated_script_runs.validation_and_runtime_summaries",
        "input_run_count": scorecard["input_run_count"],
        "reask_candidate_count": reask_candidate_count,
        "plan_status": plan_status,
        "prompt_context_policy": {
            "include_compact_profiles": True,
            "include_raw_validation_payload": False,
            "include_raw_urls": False,
            "include_raw_field_values": False,
            "include_raw_prompt_or_completion": False,
        },
        "repair_batch_limit": SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_batch_count": len(repair_batch_preview),
        "repair_batch_total_count": repair_batch_total_count,
        "repair_batch_truncated": repair_batch_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "repair_batches": repair_batch_preview,
        "limitations": limitations,
    }


def _promotion_readiness_profile(
    run_summaries: list[dict[str, object]],
    *,
    candidate_profile_limit: int = SCORECARD_PROFILE_ITEM_LIMIT,
) -> dict[str, object]:
    candidates: dict[int, dict[str, object]] = {}
    profiled_run_count = 0
    for run_summary in run_summaries:
        script_id = _int_summary_value(run_summary.get("script_id"))
        run_id = _int_summary_value(run_summary.get("id"))
        if script_id is None or run_id is None:
            continue
        candidate = candidates.setdefault(
            script_id,
            {
                "script_id": script_id,
                "latest_run_id": run_id,
                "run_count": 0,
                "validation_profiled_run_count": 0,
                "saved_information_profiled_run_count": 0,
                "accepted_run_count": 0,
                "needs_review_run_count": 0,
                "needs_repair_run_count": 0,
                "failed_expectation_count": 0,
                "saved_trial_count": 0,
                "saved_observation_count": 0,
                "readability_signal_count": 0,
                "low_noise_readable_count": 0,
                "record_identity_profiled_run_count": 0,
                "near_duplicate_storage_skip_candidate_count": 0,
                "near_duplicate_storage_skip_cluster_count": 0,
            },
        )
        candidate["latest_run_id"] = max(int(candidate["latest_run_id"]), run_id)
        candidate["run_count"] = int(candidate["run_count"]) + 1
        acceptance = run_summary.get("acceptance")
        acceptance_status = acceptance.get("status") if isinstance(acceptance, dict) else None
        if acceptance_status == "accepted":
            candidate["accepted_run_count"] = int(candidate["accepted_run_count"]) + 1
        elif acceptance_status == "needs_review":
            candidate["needs_review_run_count"] = int(candidate["needs_review_run_count"]) + 1

        validation_summary = run_summary.get("validation_outcome_summary")
        if isinstance(validation_summary, dict):
            profiled_run_count += 1
            candidate["validation_profiled_run_count"] = int(candidate["validation_profiled_run_count"]) + 1
            failed_expectation_count = _int_summary_value(validation_summary.get("failed_expectation_count")) or 0
            candidate["failed_expectation_count"] = int(candidate["failed_expectation_count"]) + failed_expectation_count
            if _optional_str(validation_summary.get("quality_gate_status")) == "needs_repair":
                candidate["needs_repair_run_count"] = int(candidate["needs_repair_run_count"]) + 1

        saved_summary = run_summary.get("saved_information_summary")
        if isinstance(saved_summary, dict):
            candidate["saved_information_profiled_run_count"] = int(
                candidate["saved_information_profiled_run_count"]
            ) + 1
            trial_count = _int_summary_value(saved_summary.get("trial_count")) or 0
            result_with_structured_fields_count = (
                _int_summary_value(saved_summary.get("result_with_structured_fields_count")) or 0
            )
            saved_record_count = _int_summary_value(saved_summary.get("saved_record_count")) or 0
            candidate["saved_trial_count"] = int(candidate["saved_trial_count"]) + trial_count
            candidate["saved_observation_count"] = int(candidate["saved_observation_count"]) + min(
                trial_count,
                result_with_structured_fields_count + saved_record_count,
            )
            candidate["readability_signal_count"] = int(candidate["readability_signal_count"]) + (
                _int_summary_value(saved_summary.get("readability_signal_count")) or 0
            )
            candidate["low_noise_readable_count"] = int(candidate["low_noise_readable_count"]) + (
                _int_summary_value(saved_summary.get("low_noise_readable_count")) or 0
            )
            record_identity = saved_summary.get("record_identity_evidence")
            identity_digest_count = (
                _int_summary_value(record_identity.get("identity_digest_count"))
                if isinstance(record_identity, dict)
                else 0
            ) or 0
            if identity_digest_count > 0:
                candidate["record_identity_profiled_run_count"] = int(
                    candidate["record_identity_profiled_run_count"]
                ) + 1
            advisory = saved_summary.get("near_duplicate_storage_skip_advisory")
            if isinstance(advisory, dict):
                candidate["near_duplicate_storage_skip_candidate_count"] = int(
                    candidate["near_duplicate_storage_skip_candidate_count"]
                ) + (_int_summary_value(advisory.get("near_duplicate_candidate_count")) or 0)
                candidate["near_duplicate_storage_skip_cluster_count"] = int(
                    candidate["near_duplicate_storage_skip_cluster_count"]
                ) + (_int_summary_value(advisory.get("near_duplicate_cluster_count")) or 0)

    candidate_profiles: list[dict[str, object]] = []
    promotion_status_counts: dict[str, int] = {}
    for candidate in candidates.values():
        saved_trial_count = int(candidate.pop("saved_trial_count"))
        saved_observation_count = int(candidate.pop("saved_observation_count"))
        readability_signal_count = int(candidate.pop("readability_signal_count"))
        low_noise_readable_count = int(candidate.pop("low_noise_readable_count"))
        saved_information_hit_rate = (
            round(saved_observation_count / saved_trial_count, 2) if saved_trial_count else 0.0
        )
        low_noise_readable_rate = (
            round(low_noise_readable_count / readability_signal_count, 2) if readability_signal_count else 0.0
        )
        blockers: list[str] = []
        if int(candidate["validation_profiled_run_count"]) == 0:
            blockers.append("validation_outcome_missing")
        if int(candidate["saved_information_profiled_run_count"]) == 0:
            blockers.append("saved_information_missing")
        if blockers:
            promotion_status = "insufficient_evidence"
        elif int(candidate["needs_repair_run_count"]) > 0 or int(candidate["failed_expectation_count"]) > 0:
            promotion_status = "needs_repair"
            blockers = ["validation_failures_present"]
        else:
            if int(candidate["accepted_run_count"]) <= 0:
                blockers.append("accepted_run_missing")
            if saved_information_hit_rate < 0.8:
                blockers.append("saved_information_hit_rate_below_threshold")
            if low_noise_readable_rate < 0.5:
                blockers.append("low_noise_readable_rate_below_threshold")
            if int(candidate["record_identity_profiled_run_count"]) <= 0:
                blockers.append("record_identity_evidence_missing")
            if int(candidate["near_duplicate_storage_skip_candidate_count"]) > 0:
                blockers.append("near_duplicate_storage_skip_pressure_present")
            promotion_status = "review_candidate" if not blockers else "insufficient_evidence"
            if blockers == ["near_duplicate_storage_skip_pressure_present"]:
                promotion_status = "needs_repair"

        promotion_status_counts[promotion_status] = promotion_status_counts.get(promotion_status, 0) + 1
        candidate_profiles.append(
            {
                "script_id": candidate["script_id"],
                "latest_run_id": candidate["latest_run_id"],
                "run_count": candidate["run_count"],
                "validation_profiled_run_count": candidate["validation_profiled_run_count"],
                "saved_information_profiled_run_count": candidate["saved_information_profiled_run_count"],
                "accepted_run_count": candidate["accepted_run_count"],
                "needs_review_run_count": candidate["needs_review_run_count"],
                "needs_repair_run_count": candidate["needs_repair_run_count"],
                "failed_expectation_count": candidate["failed_expectation_count"],
                "saved_information_hit_rate": saved_information_hit_rate,
                "low_noise_readable_rate": low_noise_readable_rate,
                "record_identity_profiled_run_count": candidate["record_identity_profiled_run_count"],
                "near_duplicate_storage_skip_candidate_count": candidate[
                    "near_duplicate_storage_skip_candidate_count"
                ],
                "near_duplicate_storage_skip_cluster_count": candidate[
                    "near_duplicate_storage_skip_cluster_count"
                ],
                "promotion_status": promotion_status,
                "blockers": blockers,
            }
        )

    status_rank = {"review_candidate": 0, "needs_repair": 1, "insufficient_evidence": 2}
    candidate_profiles.sort(
        key=lambda item: (
            status_rank.get(str(item["promotion_status"]), 99),
            int(item["script_id"]),
        )
    )
    candidate_profile_total_count = len(candidate_profiles)
    candidate_profile_preview = candidate_profiles[:candidate_profile_limit]
    return {
        "profile": PROMOTION_READINESS_PROFILE,
        "source": "generated_script_runs.validation_outcome_summary_and_saved_information_summary",
        "input_run_count": len(run_summaries),
        "profiled_run_count": profiled_run_count,
        "script_count": len(candidates),
        "promotion_status_counts": dict(sorted(promotion_status_counts.items())),
        "candidate_profile_limit": candidate_profile_limit,
        "candidate_profile_count": len(candidate_profile_preview),
        "candidate_profile_total_count": candidate_profile_total_count,
        "candidate_profile_truncated": candidate_profile_total_count > SCORECARD_PROFILE_ITEM_LIMIT,
        "candidate_profiles": candidate_profile_preview,
        "thresholds": {
            "min_saved_information_hit_rate": 0.8,
            "min_low_noise_readable_rate": 0.5,
            "max_near_duplicate_storage_skip_candidate_count": 0,
            "requires_record_identity_evidence": True,
            "requires_accepted_run": True,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_raw_text_store",
            "not_prompt_retry",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }


def _script_registry_status(script: object) -> str:
    value = getattr(script, "status", None)
    status = getattr(value, "value", value)
    text = _optional_str(status)
    return text or "unknown"


def _generated_crawler_deployment_script_profile(
    *,
    script_id: int,
    registry_status: str,
    is_active: bool,
    promotion: dict[str, object] | None,
) -> dict[str, object]:
    latest_run_id = _int_summary_value(promotion.get("latest_run_id")) if isinstance(promotion, dict) else None
    promotion_status = (
        _optional_str(promotion.get("promotion_status"))
        if isinstance(promotion, dict)
        else None
    )
    blockers = _string_list(promotion.get("blockers")) if isinstance(promotion, dict) else ["no_recent_generated_run"]
    deployment_status = _generated_crawler_deployment_status(
        registry_status=registry_status,
        is_active=is_active,
        promotion_status=promotion_status,
    )
    return {
        "script_id": script_id,
        "registry_status": registry_status,
        "is_active": is_active,
        "latest_run_id": latest_run_id,
        "promotion_status": promotion_status,
        "deployment_status": deployment_status,
        "accepted_run_count": _int_summary_value(promotion.get("accepted_run_count")) if isinstance(promotion, dict) else 0,
        "failed_expectation_count": (
            _int_summary_value(promotion.get("failed_expectation_count")) if isinstance(promotion, dict) else 0
        ),
        "saved_information_hit_rate": (
            _float_payload_value(promotion.get("saved_information_hit_rate")) if isinstance(promotion, dict) else 0.0
        ),
        "low_noise_readable_rate": (
            _float_payload_value(promotion.get("low_noise_readable_rate")) if isinstance(promotion, dict) else 0.0
        ),
        "blockers": blockers,
    }


def _generated_crawler_deployment_status(
    *,
    registry_status: str,
    is_active: bool,
    promotion_status: str | None,
) -> str:
    if registry_status == "disabled" or not is_active:
        return "disabled"
    if registry_status == "active":
        return "active"
    if promotion_status == "review_candidate":
        return "ready_for_review"
    if promotion_status == "needs_repair":
        return "needs_repair"
    return "insufficient_evidence"


def _generated_deployment_status_sort_key(status: str) -> int:
    return {
        "active": 0,
        "ready_for_review": 1,
        "needs_repair": 2,
        "insufficient_evidence": 3,
        "disabled": 4,
    }.get(status, 99)


def _generated_crawler_automation_candidate(
    script_profile: dict[str, object],
    *,
    automation_kind: str,
    automation_status: str,
    trigger: str,
    include_blockers: bool = False,
) -> dict[str, object]:
    script_id = _int_summary_value(script_profile.get("script_id")) or 0
    latest_run_id = _int_summary_value(script_profile.get("latest_run_id"))
    deployment_status = _optional_str(script_profile.get("deployment_status")) or "unknown"
    candidate: dict[str, object] = {
        "script_id": script_id,
        "automation_kind": automation_kind,
        "automation_status": automation_status,
        "deployment_status": deployment_status,
        "latest_run_id": latest_run_id,
        "run_key": _generated_crawler_automation_run_key(
            automation_kind=automation_kind,
            script_id=script_id,
            latest_run_id=latest_run_id,
            deployment_status=deployment_status,
        ),
        "trigger": trigger,
        "cursor": {"latest_run_id": latest_run_id},
    }
    if include_blockers:
        candidate["blockers"] = _string_list(script_profile.get("blockers"))
    return candidate


def _generated_crawler_automation_run_key(
    *,
    automation_kind: str,
    script_id: int,
    latest_run_id: int | None,
    deployment_status: str,
) -> str:
    run_id_part = f"run-{latest_run_id}" if latest_run_id is not None else "run-none"
    return f"generated-crawler:{automation_kind}:script-{script_id}:{run_id_part}:status-{deployment_status}"


def _generated_crawler_automation_plan_candidates(plan: dict[str, object]) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    for field in ("schedule_candidates", "sensor_candidates", "repair_candidates"):
        value = plan.get(field)
        if not isinstance(value, list):
            continue
        candidates.extend(candidate for candidate in value if isinstance(candidate, dict))
    return candidates


def _generated_crawler_automation_request_json(
    *,
    plan: dict[str, object],
    candidate: dict[str, object],
) -> dict[str, object]:
    compact_candidate = {
        "script_id": _int_summary_value(candidate.get("script_id")),
        "latest_run_id": _int_summary_value(candidate.get("latest_run_id")),
        "automation_kind": _optional_str(candidate.get("automation_kind")),
        "automation_status": _optional_str(candidate.get("automation_status")),
        "deployment_status": _optional_str(candidate.get("deployment_status")),
        "trigger": _optional_str(candidate.get("trigger")),
        "run_key": _optional_str(candidate.get("run_key")),
        "cursor": candidate.get("cursor") if isinstance(candidate.get("cursor"), dict) else {},
    }
    blockers = _string_list(candidate.get("blockers"))
    if blockers:
        compact_candidate["blockers"] = blockers
    return {
        "profile": "temporal-inspired-generated-crawler-automation-request-v1",
        "source": "generated_crawler_automation_plan",
        "candidate": compact_candidate,
        "run_key_policy": plan.get("run_key_policy") if isinstance(plan.get("run_key_policy"), dict) else {},
        "cursor_plan": plan.get("cursor_plan") if isinstance(plan.get("cursor_plan"), dict) else {},
        "execution_policy": {
            "launch_crawler": False,
            "requires_manual_or_future_worker": True,
        },
        "limitations": [
            "request_metadata_only",
            "not_workflow_history",
            "not_crawler_execution",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _serialize_generated_crawler_automation_request(
    row: object,
    *,
    request_status: str,
    include_requested_at: bool = False,
    include_claim_metadata: bool = False,
    include_completion_metadata: bool = False,
) -> dict[str, object]:
    payload = {
        "request_id": _int_summary_value(getattr(row, "id", None)),
        "run_key": _optional_str(getattr(row, "run_key", None)),
        "script_id": _int_summary_value(getattr(row, "script_id", None)),
        "latest_run_id": _int_summary_value(getattr(row, "latest_run_id", None)),
        "automation_kind": _optional_str(getattr(row, "automation_kind", None)),
        "automation_status": _optional_str(getattr(row, "automation_status", None)),
        "deployment_status": _optional_str(getattr(row, "deployment_status", None)),
        "trigger": _optional_str(getattr(row, "trigger", None)),
        "request_status": request_status,
    }
    if include_requested_at:
        requested_at = getattr(row, "requested_at", None)
        payload["requested_at"] = requested_at.isoformat() if requested_at is not None else None
    if include_claim_metadata:
        claimed_at = getattr(row, "claimed_at", None)
        claim_expires_at = getattr(row, "claim_expires_at", None)
        payload["claimed_by_worker"] = _optional_str(getattr(row, "claimed_by_worker", None))
        payload["claimed_at"] = claimed_at.isoformat() if claimed_at is not None else None
        payload["claim_expires_at"] = claim_expires_at.isoformat() if claim_expires_at is not None else None
        payload["claim_token_hash_prefix"] = _optional_str(getattr(row, "claim_token_hash_prefix", None))
        payload["claim_count"] = _int_summary_value(getattr(row, "claim_count", None)) or 0
    if include_completion_metadata:
        completed_at = getattr(row, "completed_at", None)
        payload["completed_at"] = completed_at.isoformat() if completed_at is not None else None
        payload["completion_status"] = _optional_str(getattr(row, "completion_status", None))
    return payload


def _generated_crawler_automation_claim_response(
    *,
    row: object | None,
    claim_status: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    claim_expires_at: datetime,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    request_status = _optional_str(getattr(row, "request_status", None)) or claim_status
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_PROFILE,
        "source": "generated_crawler_automation_requests",
        "claim_status": claim_status,
        "request_id": request_id,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=request_status,
                include_requested_at=True,
                include_claim_metadata=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": {"launch_crawler": False, "claim_only": True},
        "limitations": [
            "claim_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_crawler_automation_claim_next_response(
    *,
    row: object | None,
    claim_next_result: str,
    worker_id: str,
    automation_kind_filter: str | None,
    automation_status_filter: str | None,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    claim_expires_at: datetime,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    request_status = _optional_str(getattr(row, "request_status", None)) or claim_next_result
    payload = {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_NEXT_PROFILE,
        "source": "generated_crawler_automation_requests",
        "claim_next_result": claim_next_result,
        "request_id": request_id,
        "worker_id": worker_id,
        "automation_kind_filter": automation_kind_filter,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=request_status,
                include_requested_at=True,
                include_claim_metadata=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": _generated_crawler_claim_next_execution_policy(
            automation_kind_filter,
            automation_status_filter=automation_status_filter,
        ),
        "limitations": [
            "claim_next_only",
            "bounded_pending_scan",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    if automation_status_filter is not None:
        payload["automation_status_filter"] = automation_status_filter
    return payload


def _generated_crawler_claim_next_execution_policy(
    automation_kind_filter: str | None,
    *,
    automation_status_filter: str | None = None,
) -> dict[str, object]:
    policy: dict[str, object] = {"launch_crawler": False, "claim_next_only": True}
    if automation_kind_filter is not None:
        policy["automation_kind_filter"] = automation_kind_filter
    if automation_status_filter is not None:
        policy["automation_status_filter"] = automation_status_filter
    return policy


def _empty_generated_crawler_pending_age_buckets() -> dict[str, int]:
    return {"lt_5m": 0, "5m_to_1h": 0, "1h_to_6h": 0, "gte_6h": 0}


def _generated_crawler_pending_age_bucket(age_seconds: int) -> str:
    if age_seconds < 300:
        return "lt_5m"
    if age_seconds < 3600:
        return "5m_to_1h"
    if age_seconds < 21600:
        return "1h_to_6h"
    return "gte_6h"


def _generated_crawler_automation_claim_next_preview_response(
    *,
    row: object | None,
    automation_kind_filter: str | None,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    execution_policy: dict[str, object] = {"launch_crawler": False, "read_only": True}
    if automation_kind_filter is not None:
        execution_policy["automation_kind_filter"] = automation_kind_filter
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_CLAIM_NEXT_PREVIEW_PROFILE,
        "source": "generated_crawler_automation_requests",
        "preview_result": "pending_request_available" if row is not None else "no_pending_request",
        "request_id": request_id,
        "automation_kind_filter": automation_kind_filter,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=_optional_str(getattr(row, "request_status", None)) or "pending",
                include_requested_at=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": execution_policy,
        "limitations": [
            "read_only_claim_next_preview",
            "bounded_pending_scan",
            "not_request_claim",
            "not_worker_lease",
            "not_claim_token_creation",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_crawler_automation_heartbeat_response(
    *,
    row: object | None,
    heartbeat_result: str,
    worker_id: str,
    worker_stage: str,
    heartbeat_at: datetime,
    claim_token_hash_prefix: str | None,
    progress_summary: dict[str, object],
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    request_status = _optional_str(getattr(row, "request_status", None)) or heartbeat_result
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_HEARTBEAT_PROFILE,
        "source": "generated_crawler_automation_requests",
        "heartbeat_result": heartbeat_result,
        "request_id": request_id,
        "worker_id": worker_id,
        "worker_stage": worker_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": progress_summary,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=request_status,
                include_requested_at=True,
                include_claim_metadata=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": {"launch_crawler": False, "heartbeat_only": True},
        "limitations": [
            "heartbeat_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_progress_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_background_heartbeat_loop",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_crawler_automation_completion_response(
    *,
    row: object | None,
    completion_result: str,
    worker_id: str,
    completion_status: str | None,
    completed_at: datetime,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    request_status = _optional_str(getattr(row, "request_status", None)) or completion_result
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_COMPLETION_PROFILE,
        "source": "generated_crawler_automation_requests",
        "completion_result": completion_result,
        "request_id": request_id,
        "worker_id": worker_id,
        "completion_status": completion_status,
        "completed_at": completed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=request_status,
                include_requested_at=True,
                include_claim_metadata=True,
                include_completion_metadata=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": {"launch_crawler": False, "completion_only": True},
        "limitations": [
            "completion_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat",
            "not_claim_renewal",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_crawler_automation_renewal_response(
    *,
    row: object | None,
    renewal_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    renewed_at: datetime,
    claim_expires_at: datetime,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    request_status = _optional_str(getattr(row, "request_status", None)) or renewal_result
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_RENEWAL_PROFILE,
        "source": "generated_crawler_automation_requests",
        "renewal_result": renewal_result,
        "request_id": request_id,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "renewed_at": renewed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=request_status,
                include_requested_at=True,
                include_claim_metadata=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": {"launch_crawler": False, "renewal_only": True},
        "limitations": [
            "renewal_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_background_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _generated_crawler_automation_requeue_response(
    *,
    row: object | None,
    requeue_result: str,
    reviewer: str,
    requeued_at: datetime,
    previous_status: str | None,
    previous_claim_count: int,
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_REQUEUE_PROFILE,
        "source": "generated_crawler_automation_requests",
        "requeue_result": requeue_result,
        "request_id": request_id,
        "reviewer": reviewer,
        "requeued_at": requeued_at.isoformat(),
        "previous_status": previous_status,
        "previous_claim_count": previous_claim_count,
        "reset_claim_count": requeue_result == "requeued",
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=_optional_str(getattr(row, "request_status", None)) or requeue_result,
                include_requested_at=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": {"launch_crawler": False, "requeue_only": True, "reset_claim_count": True},
        "limitations": [
            "manual_requeue_only",
            "failed_request_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_request_claim",
            "not_worker_heartbeat_loop",
            "not_background_redrive_task",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }


def _generated_crawler_automation_retry_requeue_response(
    *,
    row: object | None,
    retry_requeue_result: str,
    reviewer: str,
    requeued_at: datetime,
    previous_status: str | None,
    previous_claim_count: int,
    retry_status: str | None,
    retry_candidate_profile: dict[str, object] | None,
    retry_policy: dict[str, object],
) -> dict[str, object]:
    request_id = _int_summary_value(getattr(row, "id", None)) if row is not None else None
    execution_policy = {
        "launch_crawler": False,
        "retry_requeue_only": True,
        "policy_checked_retry": True,
        "reset_claim_count": False,
    }
    return {
        "profile": GENERATED_CRAWLER_AUTOMATION_REQUEST_RETRY_REQUEUE_PROFILE,
        "source": "generated_crawler_automation_requests",
        "retry_requeue_result": retry_requeue_result,
        "request_id": request_id,
        "reviewer": reviewer,
        "requeued_at": requeued_at.isoformat(),
        "previous_status": previous_status,
        "previous_claim_count": previous_claim_count,
        "preserved_claim_count": (
            previous_claim_count if retry_requeue_result == "retry_requeued" else None
        ),
        "retry_status": retry_status,
        "retry_policy": retry_policy,
        "retry_candidate_profile": retry_candidate_profile,
        "request": (
            _serialize_generated_crawler_automation_request(
                row,
                request_status=_optional_str(getattr(row, "request_status", None)) or retry_requeue_result,
                include_requested_at=True,
            )
            if row is not None
            else None
        ),
        "execution_policy": execution_policy,
        "limitations": [
            "policy_checked_retry_requeue_only",
            "failed_request_only",
            "retry_ready_only",
            "claim_count_preserved",
            "not_background_retry_worker",
            "not_bulk_redrive",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_request_claim",
            "not_worker_lease",
            "not_worker_heartbeat_loop",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }


def _generated_crawler_previous_claim_metadata(row: object) -> dict[str, object]:
    claimed_at = getattr(row, "claimed_at", None)
    claim_expires_at = getattr(row, "claim_expires_at", None)
    return {
        "claimed_by_worker": _optional_str(getattr(row, "claimed_by_worker", None)),
        "claimed_at": claimed_at.isoformat() if claimed_at is not None else None,
        "claim_expires_at": claim_expires_at.isoformat() if claim_expires_at is not None else None,
        "claim_token_hash_prefix": _optional_str(getattr(row, "claim_token_hash_prefix", None)),
        "claim_count": _int_summary_value(getattr(row, "claim_count", None)) or 0,
    }


def _generated_crawler_previous_completion_metadata(row: object) -> dict[str, object]:
    completed_at = getattr(row, "completed_at", None)
    payload: dict[str, object] = {
        "completed_at": completed_at.isoformat() if completed_at is not None else None,
        "completion_status": _optional_str(getattr(row, "completion_status", None)),
        "completion_profile": _generated_crawler_completion_profile(row),
    }
    failure_reason = _generated_crawler_failure_reason(row)
    if failure_reason is not None:
        payload["failure_reason"] = failure_reason
    completion = getattr(row, "completion_json", None)
    completion_payload = completion if isinstance(completion, dict) else {}
    max_stalled_count = _int_summary_value(completion_payload.get("max_stalled_count"))
    if max_stalled_count is not None:
        payload["max_stalled_count"] = max_stalled_count
    return payload


def _generated_crawler_heartbeat_metadata(row: object) -> dict[str, object] | None:
    claim = getattr(row, "claim_json", None)
    if not isinstance(claim, dict):
        return None
    heartbeat_at = _parse_generated_crawler_iso_datetime(claim.get("heartbeat_at"))
    if heartbeat_at is None:
        return None
    worker_stage = _optional_str(claim.get("worker_stage"))
    if worker_stage is None:
        return None
    return {"heartbeat_at": heartbeat_at, "worker_stage": worker_stage}


def _parse_generated_crawler_iso_datetime(value: object) -> datetime | None:
    text = _optional_str(value)
    if text is None:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _required_worker_id(value: object) -> str:
    worker_id = _optional_str(value)
    if worker_id is None:
        raise ValueError("worker_id is required")
    if len(worker_id) > 120:
        raise ValueError("worker_id must be 120 characters or fewer")
    return worker_id


def _required_claim_token(value: object) -> str:
    claim_token = _optional_str(value)
    if claim_token is None:
        raise ValueError("claim_token is required")
    return claim_token


def _required_generated_crawler_completion_status(value: object) -> str:
    status = _optional_str(value)
    if status not in {"completed", "failed"}:
        raise ValueError("completion_status must be completed or failed")
    return status


def _required_generated_crawler_worker_stage(value: object) -> str:
    stage = _optional_str(value)
    allowed_stages = {"claimed", "fetching", "executing", "saving", "completing"}
    if stage not in allowed_stages:
        raise ValueError("worker_stage must be claimed, fetching, executing, saving, or completing")
    return stage


def _optional_generated_crawler_automation_kind(value: object) -> str | None:
    automation_kind = _optional_str(value)
    if automation_kind is None:
        return None
    if automation_kind not in {"schedule", "sensor", "repair"}:
        raise ValueError("automation_kind must be schedule, sensor, or repair")
    return automation_kind


def _optional_generated_crawler_automation_status(value: object) -> str | None:
    automation_status = _optional_str(value)
    if automation_status is None:
        return None
    if len(automation_status) > 120:
        raise ValueError("automation_status must be 120 characters or fewer")
    return automation_status


def _required_generated_crawler_requeue_reviewer(value: object) -> str:
    reviewer = _optional_str(value)
    if reviewer is None:
        raise ValueError("reviewer is required")
    if len(reviewer) > 120:
        raise ValueError("reviewer must be 120 characters or fewer")
    return reviewer


def _optional_generated_crawler_repair_action(value: object) -> str | None:
    repair_action = _optional_str(value)
    if repair_action is None:
        return None
    allowed_actions = {
        "manual_review_before_requeue",
        "prioritize_generated_spec_or_schema_repair",
        "inspect_worker_runtime",
        "inspect_failed_request_summary",
    }
    if repair_action not in allowed_actions:
        raise ValueError(
            "repair_action must be manual_review_before_requeue, "
            "prioritize_generated_spec_or_schema_repair, inspect_worker_runtime, "
            "or inspect_failed_request_summary"
        )
    return repair_action


def _optional_generated_crawler_failure_reason_filter(value: object) -> str | None:
    failure_reason = _safe_generated_crawler_review_text(value)
    if _optional_str(value) is not None and failure_reason is None:
        raise ValueError("failure_reason must be a compact low-cardinality token")
    return failure_reason


def _generated_crawler_claim_expired(claim_expires_at: object, now: datetime) -> bool:
    if claim_expires_at is None or not isinstance(claim_expires_at, datetime):
        return False
    return claim_expires_at < now


def _generated_crawler_dead_letter_completion(row: object) -> bool:
    completion = getattr(row, "completion_json", None)
    if not isinstance(completion, dict):
        return False
    return (
        completion.get("profile")
        == "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1"
    )


def _generated_crawler_dead_letter_review_card(row: object) -> dict[str, object]:
    payload = _serialize_generated_crawler_automation_request(
        row,
        request_status=_optional_str(getattr(row, "request_status", None)) or "failed",
        include_requested_at=True,
        include_completion_metadata=True,
    )
    payload["claim_count"] = _int_summary_value(getattr(row, "claim_count", None)) or 0
    completion_profile = _generated_crawler_completion_profile(row)
    payload["completion_profile"] = completion_profile
    failure_reason = _generated_crawler_failure_reason(row)
    if failure_reason is not None:
        payload["failure_reason"] = failure_reason
    completion = getattr(row, "completion_json", None)
    completion_payload = completion if isinstance(completion, dict) else {}
    max_stalled_count = _int_summary_value(completion_payload.get("max_stalled_count"))
    if max_stalled_count is not None:
        payload["max_stalled_count"] = max_stalled_count
    error_type = _generated_crawler_completion_summary_text(row, "error_type")
    if error_type is not None:
        payload["error_type"] = error_type
    payload["review_action"] = _generated_crawler_review_action(
        dead_letter=_generated_crawler_dead_letter_completion(row),
        error_type=error_type,
    )
    return payload


def _generated_crawler_dead_letter_requeue_skip_profile(row: object) -> dict[str, object]:
    return {
        "request_id": _int_summary_value(getattr(row, "id", None)) or 0,
        "automation_kind": _optional_str(getattr(row, "automation_kind", None)) or "unknown",
        "request_status": _optional_str(getattr(row, "request_status", None)) or "unknown",
        "completion_profile": _generated_crawler_completion_profile(row),
        "failure_reason": _generated_crawler_failure_reason(row) or "unknown_failure",
        "skip_reason": "not_dead_letter_metadata",
    }


def _generated_crawler_repair_advisory_item(
    row: object,
    *,
    repair_action: str,
    advisory_priority_rank: int,
) -> dict[str, object]:
    payload = _generated_crawler_dead_letter_review_card(row)
    payload["repair_action"] = repair_action
    payload["advisory_priority_rank"] = advisory_priority_rank
    payload["dead_lettered"] = _generated_crawler_dead_letter_completion(row)
    payload.pop("review_action", None)
    payload.pop("max_stalled_count", None)
    return payload


def _generated_crawler_completion_profile(row: object) -> str:
    completion = getattr(row, "completion_json", None)
    if not isinstance(completion, dict):
        return "missing_completion_profile"
    return _optional_str(completion.get("profile")) or "missing_completion_profile"


def _generated_crawler_failure_reason(row: object) -> str | None:
    completion = getattr(row, "completion_json", None)
    completion_payload = completion if isinstance(completion, dict) else {}
    reason = _safe_generated_crawler_review_text(completion_payload.get("failure_reason"))
    if reason is not None:
        return reason
    reason = _generated_crawler_completion_summary_text(row, "reason")
    if reason is not None:
        return reason
    error_type = _generated_crawler_completion_summary_text(row, "error_type")
    if error_type is not None:
        return error_type
    return None


def _generated_crawler_completion_summary_text(row: object, key: str) -> str | None:
    completion = getattr(row, "completion_json", None)
    if not isinstance(completion, dict):
        return None
    summary = completion.get("summary")
    if not isinstance(summary, dict):
        return None
    return _safe_generated_crawler_review_text(summary.get(key))


def _safe_generated_crawler_review_text(value: object) -> str | None:
    text = _optional_str(value)
    if text is None:
        return None
    if len(text) > 160:
        return None
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return None
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return None
    return text


def _generated_crawler_review_action(*, dead_letter: bool, error_type: str | None) -> str:
    if dead_letter:
        return "manual_review_before_requeue"
    if error_type is not None:
        return "inspect_worker_failure_summary"
    return "inspect_failed_request_summary"


def _generated_crawler_improvement_repair_action(row: object, *, failure_reason: str) -> str:
    if _generated_crawler_dead_letter_completion(row) or failure_reason == "max_stalled_count_exceeded":
        return "manual_review_before_requeue"
    error_type = (_generated_crawler_completion_summary_text(row, "error_type") or "").lower()
    reason = failure_reason.lower()
    if "schema" in reason or "validation" in reason or "quality" in reason:
        return "prioritize_generated_spec_or_schema_repair"
    if "timeout" in error_type or "worker" in reason or "runtime" in reason:
        return "inspect_worker_runtime"
    return "inspect_failed_request_summary"


def _generated_crawler_improvement_action_rank(repair_action: str) -> int:
    ranks = {
        "manual_review_before_requeue": 10,
        "prioritize_generated_spec_or_schema_repair": 20,
        "inspect_worker_runtime": 30,
        "inspect_failed_request_summary": 40,
    }
    return ranks.get(repair_action, 100)


def _empty_generated_crawler_retry_backoff_buckets() -> dict[str, int]:
    return {"lt_5m": 0, "5m_to_1h": 0, "1h_to_6h": 0, "gte_6h": 0}


def _generated_crawler_retry_backoff_bucket(seconds: int) -> str:
    if seconds < 300:
        return "lt_5m"
    if seconds < 3600:
        return "5m_to_1h"
    if seconds < 21_600:
        return "1h_to_6h"
    return "gte_6h"


def _bounded_generated_crawler_retry_count(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("max_retry_count must be an integer")
    try:
        retry_count = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_retry_count must be an integer") from exc
    if retry_count < 1 or retry_count > 100:
        raise ValueError("max_retry_count must be between 1 and 100")
    return retry_count


def _bounded_generated_crawler_backoff_seconds(value: object, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer")
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc
    if seconds < 1 or seconds > 86_400:
        raise ValueError(f"{field_name} must be between 1 and 86400")
    return seconds


def _generated_crawler_retry_policy_payload(
    *,
    max_retry_count: int,
    initial_backoff_seconds: int,
    max_backoff_seconds: int,
) -> dict[str, object]:
    return {
        "reference_model": "celery_airflow_argo_retry_backoff_policy",
        "max_retry_count": max_retry_count,
        "initial_backoff_seconds": initial_backoff_seconds,
        "max_backoff_seconds": max_backoff_seconds,
        "retryable_failure_reasons": ["worker_failed", "runtime_error", "timeout", "unknown_failure"],
        "manual_review_failure_reasons": [
            "max_stalled_count_exceeded",
            "schema_validation_failed",
            "quality_validation_failed",
        ],
        "computed_from_fields": [
            "generated_crawler_automation_requests.completion_json",
            "generated_crawler_automation_requests.completed_at",
            "generated_crawler_automation_requests.claim_count",
        ],
    }


def _generated_crawler_retry_backoff_seconds(
    *,
    claim_count: int,
    initial_backoff_seconds: int,
    max_backoff_seconds: int,
) -> int:
    exponent = max(0, claim_count - 1)
    return min(initial_backoff_seconds * (2**exponent), max_backoff_seconds)


def _generated_crawler_failure_requires_manual_review(row: object, *, failure_reason: str) -> bool:
    if _generated_crawler_dead_letter_completion(row):
        return True
    reason = failure_reason.lower()
    return (
        reason == "max_stalled_count_exceeded"
        or "schema" in reason
        or "validation" in reason
        or "quality" in reason
    )


def _generated_crawler_retry_backoff_profile_item(
    row: object,
    *,
    failure_reason: str,
    max_retry_count: int,
    initial_backoff_seconds: int,
    max_backoff_seconds: int,
    observed_at: datetime,
) -> tuple[str, dict[str, object]]:
    claim_count = _int_summary_value(getattr(row, "claim_count", None)) or 0
    completed_at = getattr(row, "completed_at", None)
    backoff_seconds = _generated_crawler_retry_backoff_seconds(
        claim_count=claim_count,
        initial_backoff_seconds=initial_backoff_seconds,
        max_backoff_seconds=max_backoff_seconds,
    )
    retry_ready_at: datetime | None = None
    if isinstance(completed_at, datetime):
        retry_ready_at = completed_at + timedelta(seconds=backoff_seconds)
    manual_review_required = _generated_crawler_failure_requires_manual_review(row, failure_reason=failure_reason)
    retry_exhausted = claim_count >= max_retry_count and not manual_review_required
    retry_wait_seconds: int | None = None
    if retry_ready_at is not None:
        retry_wait_seconds = max(0, int((retry_ready_at - observed_at).total_seconds()))
    if manual_review_required:
        retry_status = "manual_review_required"
        retry_action = "manual_review_before_requeue"
    elif retry_exhausted:
        retry_status = "retry_exhausted"
        retry_action = "manual_review_before_requeue"
    elif retry_wait_seconds is not None and retry_wait_seconds > 0:
        retry_status = "retry_waiting"
        retry_action = "wait_for_backoff"
    else:
        retry_status = "retry_ready"
        retry_action = "manual_requeue_candidate"
    payload: dict[str, object] = {
        "request_id": _int_summary_value(getattr(row, "id", None)),
        "run_key": _optional_str(getattr(row, "run_key", None)),
        "script_id": _int_summary_value(getattr(row, "script_id", None)),
        "latest_run_id": _int_summary_value(getattr(row, "latest_run_id", None)),
        "automation_kind": _optional_str(getattr(row, "automation_kind", None)),
        "automation_status": _optional_str(getattr(row, "automation_status", None)),
        "deployment_status": _optional_str(getattr(row, "deployment_status", None)),
        "trigger": _optional_str(getattr(row, "trigger", None)),
        "request_status": _optional_str(getattr(row, "request_status", None)) or "failed",
        "completion_status": _optional_str(getattr(row, "completion_status", None)),
        "completed_at": completed_at.isoformat() if isinstance(completed_at, datetime) else None,
        "claim_count": claim_count,
        "failure_reason": failure_reason,
        "dead_lettered": _generated_crawler_dead_letter_completion(row),
        "backoff_seconds": backoff_seconds,
        "retry_ready_at": retry_ready_at.isoformat() if retry_ready_at is not None else None,
        "retry_after_seconds": retry_wait_seconds,
        "retry_status": retry_status,
        "retry_action": retry_action,
    }
    return retry_status, payload


def _compact_generated_crawler_completion_summary(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    allowed_keys = {
        "completion_reason",
        "crawl_job_id",
        "saved_record_count",
        "failed_record_count",
        "frontier_job_created",
        "frontier_seed_urls_enqueued",
        "skipped_record_count",
        "error_type",
        "error_count",
        "reason",
        "seed_url_count",
        "site_crawler_id",
    }
    summary: dict[str, object] = {}
    for key in sorted(allowed_keys):
        item = value.get(key)
        if isinstance(item, bool):
            summary[key] = item
        elif isinstance(item, int) and not isinstance(item, bool):
            summary[key] = item
        elif isinstance(item, float):
            summary[key] = item
        elif isinstance(item, str):
            text = item.strip()
            if text and "://" not in text and len(text) <= 160:
                summary[key] = text
    return summary


def _bounded_generated_crawler_claim_timeout(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("visibility_timeout_seconds must be an integer")
    try:
        timeout_seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("visibility_timeout_seconds must be an integer") from exc
    if timeout_seconds < 1 or timeout_seconds > 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    return timeout_seconds


def _bounded_generated_crawler_max_stalled_count(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("max_stalled_count must be an integer")
    try:
        max_stalled_count = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_stalled_count must be an integer") from exc
    if max_stalled_count < 1 or max_stalled_count > 100:
        raise ValueError("max_stalled_count must be between 1 and 100")
    return max_stalled_count


def _repair_instruction_kind(batch_type: str, name: str) -> str:
    if batch_type != "quality_metric":
        return "repair_target"
    if name == "max_template_noise_ratio":
        return "tighten_content_selection"
    if name in {"require_probably_readable", "min_readability_score", "expected_useful_text_digest"}:
        return "improve_readable_content_extraction"
    if name == "min_non_empty_structured_fields":
        return "increase_structured_field_coverage"
    if name == "min_browser_trace_steps":
        return "repair_browser_action_trace"
    return "repair_quality_metric"


def _increment_profile_counter(counter: dict[str, int], value: object) -> None:
    text = _optional_str(value)
    if text is None:
        return
    counter[text] = counter.get(text, 0) + 1


def _increment_profile_counter_for_each(counter: dict[str, int], values: object) -> None:
    if not isinstance(values, list):
        return
    for value in values:
        _increment_profile_counter(counter, value)


def _increment_profile_counter_from_profiles(counter: dict[str, int], values: object, *, key: str) -> None:
    if not isinstance(values, list):
        return
    for value in values:
        if not isinstance(value, dict):
            continue
        text = _optional_str(value.get(key))
        count = _int_summary_value(value.get("run_count")) or 0
        if text is None or count < 1:
            continue
        counter[text] = counter.get(text, 0) + count


def _profile_counter_items(counter: dict[str, int], *, label: str) -> list[dict[str, object]]:
    return [{label: key, "run_count": counter[key]} for key in sorted(counter)]


def _profile_value_count(values: object) -> int:
    if not isinstance(values, list):
        return 0
    return sum(1 for value in values if _optional_str(value) is not None)


def _int_summary_value(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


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

    benchmark_dataset_id = _optional_int(evaluation.get("benchmark_dataset_id"))
    request_source = "benchmark_dataset" if benchmark_dataset_id is not None else "inline_trial_urls"
    return {
        "profile": "apify-inspired-generated-run-v1",
        "input_store": "generated_script_runs.samples_json",
        "metadata_store": "generated_script_runs.profile_generation_evaluation_lineage_json",
        "result_sink": "generated_script_run_benchmarks",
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
            "benchmark_dataset_id": benchmark_dataset_id,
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
    benchmark_dataset_id = _optional_int(evaluation.get("benchmark_dataset_id"))
    if benchmark_dataset_id is not None:
        input_datasets.append(
            {
                "namespace": "webarchiver.generated_scripts",
                "name": f"benchmark_dataset:{benchmark_dataset_id}",
                "item_count": len(trial_results),
                "contains_raw_urls": True,
                "raw_values_in_summary": False,
            }
        )

    output_datasets: list[dict[str, object]] = [
        {
            "namespace": "webarchiver.generated_scripts",
            "name": "generated_script_run_benchmarks",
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
