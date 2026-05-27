from __future__ import annotations

import hashlib
import html
import json
import math
import re
import secrets
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import (
    CrawlerScript,
    FrontierAttempt,
    GetArtifact,
    GeneratedCrawlerAutomationRequest,
    GeneratedScriptRun,
    GeneratedSiteCrawler,
    GeneratedSiteCrawlerPayloadQualityAlertNotification,
    GeneratedSiteCrawlerPayloadExtractionWorkItem,
    GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    GeneratedSiteCrawlerPayload,
    GeneratedSiteCrawlerPayloadLshBand,
    GeneratedSiteCrawlerPayloadSimilarityVerification,
    GeneratedSiteCrawlerSelectorMaterializationRequest,
    GeneratedSiteCrawlerSelectorPatchArtifact,
    GeneratedSiteCrawlerSelectorRepairApproval,
    GeneratedSiteCrawlerSelectorRepairTrial,
    GeneratedSiteCrawlerSelectorUpdateProposal,
    PostArtifact,
)
from webarchiver.db.enums import ScriptStatus
from webarchiver.storage.factory import build_artifact_storage


GENERATED_SITE_CRAWLER_REGISTRY_PROFILE = "generated-site-crawler-registry-v1"
GENERATED_SITE_CRAWLER_SCHEDULE_REQUEST_LEDGER_PROFILE = (
    "generated-site-crawler-schedule-request-ledger-v1"
)
GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCEMENT_PROFILE = (
    "generated-site-crawler-schedule-cursor-advancement-v1"
)
GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_MAINTENANCE_PROFILE = (
    "generated-site-crawler-schedule-cursor-maintenance-tick-v1"
)
GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_PROFILE = "generated-site-crawler-schedule-worker-tick-v1"
GENERATED_SITE_CRAWLER_PAYLOAD_WRITER_PROFILE = "generated-site-crawler-useful-payload-writer-v1"
GENERATED_SITE_CRAWLER_PAYLOAD_STORAGE_PRESSURE_PROFILE = (
    "generated-site-crawler-payload-storage-pressure-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_SCHEMA_COMPATIBILITY_PROFILE = (
    "generated-site-crawler-payload-schema-compatibility-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_TREND_PROFILE = (
    "generated-site-crawler-payload-quality-trend-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_PROFILE = (
    "generated-site-crawler-payload-quality-alert-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_RUNBOOK_PROFILE = (
    "generated-site-crawler-payload-quality-runbook-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_PROMETHEUS_METRICS_PROFILE = (
    "generated-site-crawler-payload-quality-prometheus-metrics-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_PROMETHEUS_ALERT_RULES_PROFILE = (
    "generated-site-crawler-payload-quality-prometheus-alert-rules-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_WEBHOOK_PAYLOAD_PROFILE = (
    "generated-site-crawler-payload-quality-webhook-payload-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_ENQUEUE_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-enqueue-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-queue-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_ALERT_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-queue-alert-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_CLAIM_NEXT_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-claim-next-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_RECLAIM_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-expired-claim-reclaim-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_DELIVERY_RECORD_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-delivery-record-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_WORKER_TICK_PROFILE = (
    "generated-site-crawler-payload-quality-alert-notification-worker-tick-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_SELECTOR_DRIFT_REPAIR_PROFILE = (
    "generated-site-crawler-payload-selector-drift-repair-profile-v1"
)


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)
GENERATED_SITE_CRAWLER_SELECTOR_REPAIR_POLICY_PROFILE = (
    "generated-site-crawler-selector-repair-policy-profile-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_REPAIR_REQUEST_ENQUEUE_PROFILE = (
    "generated-site-crawler-selector-drift-repair-request-enqueue-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_REPAIR_TRIAL_PROFILE = (
    "generated-site-crawler-selector-drift-repair-trial-profile-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_PROFILE = (
    "generated-site-crawler-selector-drift-candidate-selector-trial-profile-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_LEDGER_PROFILE = (
    "generated-site-crawler-selector-drift-candidate-selector-trial-ledger-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_APPROVAL_PROFILE = (
    "generated-site-crawler-selector-drift-candidate-selector-trial-approval-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_UPDATE_PROPOSAL_PROFILE = (
    "generated-site-crawler-selector-drift-selector-update-proposal-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_REQUEST_PROFILE = (
    "generated-site-crawler-selector-drift-selector-materialization-request-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PLAN_PROFILE = (
    "generated-site-crawler-selector-drift-selector-materialization-plan-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PATCH_ARTIFACT_PROFILE = (
    "generated-site-crawler-selector-drift-selector-materialization-patch-artifact-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-artifact-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_VERIFICATION_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-artifact-verification-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_APPLY_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-apply-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_TRIAL_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-post-apply-trial-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_SOURCE_TRIAL_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-post-apply-source-trial-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_LIVE_PAYLOAD_TRIAL_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-post-apply-live-payload-trial-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_PROMOTION_REVIEW_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-promotion-review-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ROLLBACK_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-rollback-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HEALTH_ROLLBACK_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-health-rollback-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HOLDOUT_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-holdout-profile-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_AUTO_PROMOTION_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-auto-promotion-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_REGISTRY_PROMOTION_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-registry-promotion-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCRIPT_REGISTRY_ACTIVATION_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-script-registry-activation-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_DEPLOYMENT_ROLLOUT_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-deployment-rollout-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_ACTIVATION_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-schedule-activation-controller-v1"
)
GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_REQUEST_ENQUEUE_PROFILE = (
    "generated-site-crawler-selector-drift-selector-patch-schedule-request-enqueue-controller-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_LSH_CANDIDATE_PROFILE = (
    "generated-site-crawler-payload-lsh-candidate-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_PROFILE = (
    "generated-site-crawler-payload-lsh-similarity-verification-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_LEDGER_PROFILE = (
    "generated-site-crawler-payload-lsh-similarity-verification-ledger-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_SIMILARITY_STORAGE_GATE_PREVIEW_PROFILE = (
    "generated-site-crawler-payload-similarity-storage-gate-preview-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_FIELD_SIMILARITY_CANDIDATE_PROFILE = (
    "generated-site-crawler-payload-field-similarity-candidate-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_FIELD_SIMILARITY_STORAGE_GATE_PREVIEW_PROFILE = (
    "generated-site-crawler-payload-field-similarity-storage-gate-preview-v1"
)
GENERATED_SITE_CRAWLER_FRONTIER_RESULT_HANDOFF_PROFILE = (
    "generated-site-crawler-frontier-result-handoff-profile-v1"
)
GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_WRITER_CANDIDATE_PROFILE = (
    "generated-site-crawler-frontier-payload-writer-candidate-profile-v1"
)
GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE = (
    "generated-site-crawler-frontier-payload-extraction-write-next-v1"
)
GENERATED_SITE_CRAWLER_FRONTIER_BASELINE_PAYLOAD_EXTRACTION_PROFILE = (
    "generated-site-crawler-frontier-baseline-useful-payload-v1"
)
GENERATED_SITE_CRAWLER_FRONTIER_SCHEMA_GUIDED_PAYLOAD_EXTRACTION_PROFILE = (
    "generated-site-crawler-frontier-schema-guided-useful-payload-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_ENQUEUE_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-enqueue-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_CLAIM_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-claim-next-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_COMPLETION_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-completion-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_HEARTBEAT_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-heartbeat-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_RENEWAL_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_LIVENESS_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_RECLAIM_PROFILE = (
    "generated-site-crawler-payload-extraction-work-item-expired-claim-reclaim-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_ACQUIRE_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-lease-acquire-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RENEWAL_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-lease-renewal-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RELEASE_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-lease-release-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_EXPIRE_STALE_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_LIVENESS_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1"
)
GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_FLEET_PROFILE = (
    "generated-site-crawler-payload-extraction-worker-fleet-profile-v1"
)
SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE = "generated-site-crawler-single-payload-storage-contract-v1"
CONTENT_SIGNATURE_ALGORITHM = "normalized-payload-sha256-v1"
MINHASH_LSH_ALGORITHM = "minhash-lsh-token-shingle-v1"
DEFAULT_MINHASH_PERMUTATION_COUNT = 32
DEFAULT_LSH_BAND_COUNT = 8
DEFAULT_PAYLOAD_SIMILARITY_MAX_READ_BYTES = 262_144
MAX_PAYLOAD_SIMILARITY_MAX_READ_BYTES = 1_048_576
DEFAULT_SELECTOR_PATCH_MAX_READ_BYTES = 65_536
MAX_SELECTOR_PATCH_MAX_READ_BYTES = 262_144
DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES = 262_144
MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES = 1_048_576
DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS = 20_000
MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS = 100_000

ALLOWED_CRAWLER_STATUSES = {"draft", "trial", "active", "paused", "retired"}
ALLOWED_DEPLOYMENT_STATUSES = {"not_deployed", "trial", "deployed", "rolled_back"}
ALLOWED_SCHEDULE_STATUSES = {"inactive", "active", "paused"}
ALLOWED_REVIEW_STATUSES = {"unreviewed", "approved", "rejected", "needs_changes"}
ALLOWED_PAYLOAD_KINDS = {
    "raw_response_body",
    "compressed_text_payload",
    "ai_useful_payload",
    "structured_useful_payload",
}
GENERATED_USEFUL_PAYLOAD_KINDS = {
    "compressed_text_payload",
    "ai_useful_payload",
    "structured_useful_payload",
}
FORBIDDEN_PROVENANCE_KEYS = {
    "body",
    "field_value",
    "field_values",
    "html",
    "page_text",
    "payload",
    "raw_field_value",
    "raw_field_values",
    "raw_fields",
    "raw_html",
    "raw_payload",
    "raw_text",
    "response_body",
}
FIELD_EVIDENCE_PROVENANCE_KEYS = {
    "extracted_field_evidence",
    "field_evidence",
    "field_quality_evidence",
}


class GeneratedSiteCrawlerService:
    def create_site_crawler(
        self,
        db: Session,
        *,
        crawler_key: str,
        script_id: int,
        scope: dict[str, Any],
        topic_objective: dict[str, Any],
        schedule: dict[str, Any],
        quality_slo: dict[str, Any],
        storage_policy: dict[str, Any],
        apex_domain_id: int | None = None,
        latest_run_id: int | None = None,
        route_package_id: int | None = None,
        site_name: str | None = None,
        owner: str | None = None,
        status: str = "draft",
        deployment_status: str = "not_deployed",
        schedule_status: str = "inactive",
        review_status: str = "unreviewed",
        seed_urls: list[Any] | None = None,
        field_schema: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        next_due_at: datetime | None = None,
    ) -> dict[str, object]:
        row = GeneratedSiteCrawler(
            crawler_key=_normalize_crawler_key(crawler_key),
            apex_domain_id=_optional_positive_int(apex_domain_id, field_name="apex_domain_id"),
            script_id=_required_positive_int(script_id, field_name="script_id"),
            latest_run_id=_optional_positive_int(latest_run_id, field_name="latest_run_id"),
            route_package_id=_optional_positive_int(route_package_id, field_name="route_package_id"),
            site_name=_optional_text(site_name, field_name="site_name", max_length=255),
            owner=_optional_text(owner, field_name="owner", max_length=120),
            status=_normalize_choice(status, field_name="status", allowed=ALLOWED_CRAWLER_STATUSES),
            deployment_status=_normalize_choice(
                deployment_status,
                field_name="deployment_status",
                allowed=ALLOWED_DEPLOYMENT_STATUSES,
            ),
            schedule_status=_normalize_choice(
                schedule_status,
                field_name="schedule_status",
                allowed=ALLOWED_SCHEDULE_STATUSES,
            ),
            review_status=_normalize_choice(
                review_status,
                field_name="review_status",
                allowed=ALLOWED_REVIEW_STATUSES,
            ),
            scope_json=_normalize_scope(scope),
            seed_urls_json=_normalize_seed_urls(seed_urls),
            topic_objective_json=_normalize_topic_objective(topic_objective),
            schedule_json=_normalize_schedule(schedule),
            field_schema_json=_normalize_optional_dict(field_schema, field_name="field_schema"),
            quality_slo_json=_normalize_quality_slo(quality_slo),
            storage_policy_json=_normalize_storage_policy(storage_policy),
            next_due_at=next_due_at,
            metadata_json=_normalize_optional_dict(metadata, field_name="metadata"),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return serialize_generated_site_crawler(row)

    def list_site_crawlers(
        self,
        db: Session,
        *,
        limit: int = 20,
        status: str | None = None,
        schedule_status: str | None = None,
        review_status: str | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        query = db.query(GeneratedSiteCrawler)
        status_filter = None
        schedule_status_filter = None
        review_status_filter = None
        if status is not None:
            status_filter = _normalize_choice(status, field_name="status", allowed=ALLOWED_CRAWLER_STATUSES)
            query = query.filter(GeneratedSiteCrawler.status == status_filter)
        if schedule_status is not None:
            schedule_status_filter = _normalize_choice(
                schedule_status,
                field_name="schedule_status",
                allowed=ALLOWED_SCHEDULE_STATUSES,
            )
            query = query.filter(GeneratedSiteCrawler.schedule_status == schedule_status_filter)
        if review_status is not None:
            review_status_filter = _normalize_choice(
                review_status,
                field_name="review_status",
                allowed=ALLOWED_REVIEW_STATUSES,
            )
            query = query.filter(GeneratedSiteCrawler.review_status == review_status_filter)
        rows = (
            query.order_by(GeneratedSiteCrawler.updated_at.desc(), GeneratedSiteCrawler.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        returned_rows = rows[:bounded_limit]
        status_counts: dict[str, int] = {}
        schedule_status_counts: dict[str, int] = {}
        review_status_counts: dict[str, int] = {}
        for row in returned_rows:
            status_counts[row.status] = status_counts.get(row.status, 0) + 1
            schedule_status_counts[row.schedule_status] = schedule_status_counts.get(row.schedule_status, 0) + 1
            review_status_counts[row.review_status] = review_status_counts.get(row.review_status, 0) + 1
        return {
            "profile": GENERATED_SITE_CRAWLER_REGISTRY_PROFILE,
            "source": "generated_site_crawlers",
            "limit": bounded_limit,
            "crawler_truncated": len(rows) > bounded_limit,
            "status_filter": status_filter,
            "schedule_status_filter": schedule_status_filter,
            "review_status_filter": review_status_filter,
            "status_counts": status_counts,
            "schedule_status_counts": schedule_status_counts,
            "review_status_counts": review_status_counts,
            "crawlers": [serialize_generated_site_crawler_summary(row) for row in returned_rows],
            "limitations": [
                "control_plane_only",
                "not_schedule_daemon",
                "not_crawler_execution",
                "not_payload_writer",
                "not_auto_script_promotion",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def get_site_crawler(self, db: Session, crawler_id: int) -> dict[str, object] | None:
        row = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id).one_or_none()
        if row is None:
            return None
        return serialize_generated_site_crawler(row)

    def payload_storage_pressure_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        query = db.query(GeneratedSiteCrawlerPayload)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        rows = (
            query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        payload_rows = rows[:bounded_limit]
        storage_decision_counts: dict[str, int] = {}
        decision_reason_counts: dict[str, int] = {}
        near_duplicate_decision_counts: dict[str, int] = {}
        payload_kind_counts: dict[str, int] = {}
        template_noise_bucket_counts: dict[str, int] = {}
        observed_payload_bytes = 0
        stored_payload_bytes = 0
        avoided_object_write_bytes = 0
        signature_present_count = 0
        duplicate_skipped_count = 0

        for row in payload_rows:
            storage_decision = _low_cardinality_value(getattr(row, "storage_decision", None), fallback="unknown")
            decision_reason = _low_cardinality_value(getattr(row, "decision_reason", None), fallback="unknown")
            near_duplicate_decision = _low_cardinality_value(
                getattr(row, "near_duplicate_decision", None),
                fallback="none",
            )
            payload_kind = _low_cardinality_value(getattr(row, "payload_kind", None), fallback="unknown")
            _increment_count(storage_decision_counts, storage_decision)
            _increment_count(decision_reason_counts, decision_reason)
            _increment_count(near_duplicate_decision_counts, near_duplicate_decision)
            _increment_count(payload_kind_counts, payload_kind)
            _increment_count(
                template_noise_bucket_counts,
                _template_noise_ratio_bucket(getattr(row, "template_noise_ratio", None)),
            )
            payload_size = _optional_non_negative_row_int(getattr(row, "payload_size_bytes", None))
            if payload_size is not None:
                observed_payload_bytes += payload_size
                if storage_decision == "stored":
                    stored_payload_bytes += payload_size
                elif storage_decision in {"skipped", "rejected"}:
                    avoided_object_write_bytes += payload_size
            if getattr(row, "content_signature", None):
                signature_present_count += 1
            if near_duplicate_decision in {
                "skipped_exact_signature_match",
                "skipped_cross_crawler_signature",
            }:
                duplicate_skipped_count += 1

        stored_count = storage_decision_counts.get("stored", 0)
        skipped_count = storage_decision_counts.get("skipped", 0)
        rejected_count = storage_decision_counts.get("rejected", 0)
        pressure_status = "insufficient_payload_evidence"
        if payload_rows:
            if duplicate_skipped_count or skipped_count or rejected_count:
                pressure_status = "storage_pressure_observed"
            else:
                pressure_status = "storage_pressure_not_observed"

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_STORAGE_PRESSURE_PROFILE,
            "source": "generated_site_crawler_payloads",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "sampled_payload_count": len(payload_rows),
            "payload_truncated": len(rows) > bounded_limit,
            "storage_pressure": {
                "status": pressure_status,
                "stored_payload_count": stored_count,
                "skipped_payload_count": skipped_count,
                "rejected_payload_count": rejected_count,
                "duplicate_signature_skipped_count": duplicate_skipped_count,
                "signature_present_count": signature_present_count,
                "observed_payload_bytes": observed_payload_bytes,
                "stored_payload_bytes": stored_payload_bytes,
                "avoided_object_write_bytes": avoided_object_write_bytes,
            },
            "storage_decision_counts": dict(sorted(storage_decision_counts.items())),
            "decision_reason_counts": dict(sorted(decision_reason_counts.items())),
            "near_duplicate_decision_counts": dict(sorted(near_duplicate_decision_counts.items())),
            "payload_kind_counts": dict(sorted(payload_kind_counts.items())),
            "template_noise_bucket_counts": dict(sorted(template_noise_bucket_counts.items())),
            "payload_profiles": [_serialize_payload_pressure_row(row) for row in payload_rows],
            "profile_policy": {
                "read_model": "bounded_recent_payload_ledger_rows",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "signature_scope": "same_site_crawler_or_policy_enabled_cross_crawler_exact_normalized_signature",
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_payload_rows_only",
                "not_full_ledger_scan",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "not_payload_fixity_check",
                "not_minhash_lsh_index",
                "not_semantic_dedupe_runtime",
                "not_cross_site_semantic_dedupe",
                "not_crawler_execution",
                "not_auto_repair_controller",
            ],
        }

    def payload_schema_compatibility_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        crawler = None
        if crawler_filter is not None:
            crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_filter).one_or_none()

        query = db.query(GeneratedSiteCrawlerPayload)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        rows = (
            query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        payload_rows = rows[:bounded_limit]

        expected_schema_version = _expected_schema_version(crawler)
        expected_selector_version = _expected_selector_version(crawler)
        schema_version_counts: dict[str, int] = {}
        selector_version_counts: dict[str, int] = {}
        schema_selector_pair_counts: dict[str, int] = {}
        storage_decision_counts: dict[str, int] = {}
        missing_schema_version_count = 0
        missing_selector_version_count = 0
        expected_schema_mismatch_count = 0
        expected_selector_mismatch_count = 0
        stored_payload_count = 0
        compatible_stored_payload_count = 0
        incompatible_stored_payload_count = 0

        for row in payload_rows:
            schema_version = _version_value(getattr(row, "schema_version", None))
            selector_version = _version_value(getattr(row, "selector_version", None))
            storage_decision = _low_cardinality_value(getattr(row, "storage_decision", None), fallback="unknown")
            _increment_count(schema_version_counts, schema_version)
            _increment_count(selector_version_counts, selector_version)
            _increment_count(schema_selector_pair_counts, f"{schema_version}|{selector_version}")
            _increment_count(storage_decision_counts, storage_decision)
            if schema_version == "missing":
                missing_schema_version_count += 1
            elif expected_schema_version is not None and schema_version != expected_schema_version:
                expected_schema_mismatch_count += 1
            if selector_version == "missing":
                missing_selector_version_count += 1
            elif expected_selector_version is not None and selector_version != expected_selector_version:
                expected_selector_mismatch_count += 1

            if storage_decision == "stored":
                stored_payload_count += 1
                schema_status = _version_compatibility_status(
                    observed=schema_version,
                    expected=expected_schema_version,
                )
                selector_status = _version_compatibility_status(
                    observed=selector_version,
                    expected=expected_selector_version,
                )
                if schema_status == "compatible" and selector_status == "compatible":
                    compatible_stored_payload_count += 1
                elif schema_status == "mismatch" or selector_status == "mismatch":
                    incompatible_stored_payload_count += 1

        distinct_schema_versions = sorted(
            version for version in schema_version_counts if version != "missing"
        )
        distinct_selector_versions = sorted(
            version for version in selector_version_counts if version != "missing"
        )
        compatibility_findings: list[str] = []
        if crawler_filter is not None and crawler is None:
            compatibility_findings.append("site_crawler_not_found")
        if missing_schema_version_count:
            compatibility_findings.append("missing_schema_version")
        if missing_selector_version_count:
            compatibility_findings.append("missing_selector_version")
        if len(distinct_schema_versions) > 1:
            compatibility_findings.append("multiple_schema_versions_observed")
        if len(distinct_selector_versions) > 1:
            compatibility_findings.append("multiple_selector_versions_observed")
        if expected_schema_mismatch_count:
            compatibility_findings.append("expected_schema_version_mismatch")
        if expected_selector_mismatch_count:
            compatibility_findings.append("expected_selector_version_mismatch")

        compatibility_status = "insufficient_payload_evidence"
        if payload_rows:
            if expected_schema_mismatch_count or expected_selector_mismatch_count:
                compatibility_status = "expected_version_mismatch_observed"
            elif len(distinct_schema_versions) > 1 or len(distinct_selector_versions) > 1:
                compatibility_status = "version_drift_observed"
            elif missing_schema_version_count or missing_selector_version_count:
                compatibility_status = "version_evidence_incomplete"
            else:
                compatibility_status = "compatible_recent_payloads"

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_SCHEMA_COMPATIBILITY_PROFILE,
            "source": "generated_site_crawlers_and_generated_site_crawler_payloads",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "site_crawler_found": crawler is not None if crawler_filter is not None else None,
            "sampled_payload_count": len(payload_rows),
            "payload_truncated": len(rows) > bounded_limit,
            "compatibility": {
                "status": compatibility_status,
                "expected_schema_version": expected_schema_version,
                "expected_selector_version": expected_selector_version,
                "missing_schema_version_count": missing_schema_version_count,
                "missing_selector_version_count": missing_selector_version_count,
                "expected_schema_mismatch_count": expected_schema_mismatch_count,
                "expected_selector_mismatch_count": expected_selector_mismatch_count,
                "distinct_schema_version_count": len(distinct_schema_versions),
                "distinct_selector_version_count": len(distinct_selector_versions),
                "stored_payload_count": stored_payload_count,
                "compatible_stored_payload_count": compatible_stored_payload_count,
                "incompatible_stored_payload_count": incompatible_stored_payload_count,
                "findings": compatibility_findings,
            },
            "schema_version_counts": dict(sorted(schema_version_counts.items())),
            "selector_version_counts": dict(sorted(selector_version_counts.items())),
            "schema_selector_pair_counts": dict(sorted(schema_selector_pair_counts.items())),
            "storage_decision_counts": dict(sorted(storage_decision_counts.items())),
            "payload_profiles": [
                _serialize_payload_schema_compatibility_row(
                    row,
                    expected_schema_version=expected_schema_version,
                    expected_selector_version=expected_selector_version,
                )
                for row in payload_rows
            ],
            "profile_policy": {
                "read_model": "bounded_recent_payload_ledger_rows",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "schema_source": "generated_site_crawlers.field_schema_json",
                "selector_source": "generated_site_crawlers.field_schema_json",
                "enforces_migration": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_payload_rows_only",
                "not_full_ledger_scan",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "not_payload_schema_migration",
                "not_selector_repair_controller",
                "not_crawler_execution",
                "not_auto_repair_controller",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_lsh_candidate_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        if _is_sqlalchemy_session(db):
            return _removed_payload_lsh_candidate_profile(
                limit=bounded_limit,
                site_crawler_id=crawler_filter,
                generated_run_id=run_filter,
            )
        query = db.query(GeneratedSiteCrawlerPayloadLshBand)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadLshBand.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadLshBand.generated_run_id == run_filter)
        rows = (
            query.order_by(
                GeneratedSiteCrawlerPayloadLshBand.created_at.desc(),
                GeneratedSiteCrawlerPayloadLshBand.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_rows = rows[:bounded_limit]
        band_collision_counts: dict[str, int] = {}
        candidate_bucket_truncated_count = 0
        candidate_bucket_cache: dict[tuple[int, str], list[GeneratedSiteCrawlerPayloadLshBand]] = {}
        candidate_pair_keys: set[tuple[int, int]] = set()
        candidate_pair_band_keys: set[tuple[tuple[int, int], int, str]] = set()
        candidate_pair_shared_band_counts: dict[tuple[int, int], int] = {}
        candidate_profile_by_pair: dict[tuple[int, int], dict[str, object]] = {}
        same_crawler_candidate_pair_count = 0
        cross_crawler_candidate_pair_count = 0
        for row in sampled_rows:
            payload_id = _optional_positive_int(getattr(row, "payload_id", None), field_name="payload_id")
            if payload_id is None:
                continue
            band_index = _optional_non_negative_row_int(getattr(row, "band_index", None))
            band_hash = _optional_text(getattr(row, "band_hash", None), field_name="band_hash", max_length=128)
            if band_index is None or band_hash is None:
                continue
            bucket_key = (band_index, band_hash)
            candidate_rows = candidate_bucket_cache.get(bucket_key)
            if candidate_rows is None:
                bucket_rows = (
                    db.query(GeneratedSiteCrawlerPayloadLshBand)
                    .filter(GeneratedSiteCrawlerPayloadLshBand.band_index == band_index)
                    .filter(GeneratedSiteCrawlerPayloadLshBand.band_hash == band_hash)
                    .order_by(
                        GeneratedSiteCrawlerPayloadLshBand.created_at.desc(),
                        GeneratedSiteCrawlerPayloadLshBand.id.desc(),
                    )
                    .limit(bounded_limit + 1)
                    .all()
                )
                if len(bucket_rows) > bounded_limit:
                    candidate_bucket_truncated_count += 1
                candidate_rows = bucket_rows[:bounded_limit]
                candidate_bucket_cache[bucket_key] = candidate_rows
            matches = [
                candidate
                for candidate in candidate_rows
                if getattr(candidate, "payload_id", None) != payload_id
            ]
            if not matches:
                continue
            band_key = f"{band_index}:{_plain_hash_prefix(band_hash)}"
            band_collision_counts[band_key] = band_collision_counts.get(band_key, 0) + len(matches)
            for candidate in matches:
                candidate_payload_id = _optional_positive_int(
                    getattr(candidate, "payload_id", None),
                    field_name="candidate_payload_id",
                )
                if candidate_payload_id is None:
                    continue
                pair_key = tuple(sorted((payload_id, candidate_payload_id)))
                pair_band_key = (pair_key, band_index, band_hash)
                if pair_band_key not in candidate_pair_band_keys:
                    candidate_pair_band_keys.add(pair_band_key)
                    candidate_pair_shared_band_counts[pair_key] = (
                        candidate_pair_shared_band_counts.get(pair_key, 0) + 1
                    )
                if pair_key in candidate_pair_keys:
                    continue
                candidate_pair_keys.add(pair_key)
                same_crawler = getattr(candidate, "site_crawler_id", None) == getattr(row, "site_crawler_id", None)
                if same_crawler:
                    same_crawler_candidate_pair_count += 1
                else:
                    cross_crawler_candidate_pair_count += 1
                if len(candidate_profile_by_pair) < bounded_limit:
                    candidate_profile_by_pair[pair_key] = _serialize_lsh_candidate_pair(
                        row,
                        candidate,
                        same_crawler=same_crawler,
                    )
        candidate_profiles: list[dict[str, object]] = []
        candidate_strength_counts: dict[str, int] = {}
        multi_band_candidate_pair_count = 0
        for pair_key, profile in candidate_profile_by_pair.items():
            shared_band_count = candidate_pair_shared_band_counts.get(pair_key, 0)
            lsh_band_count = _optional_positive_int(
                profile.get("lsh_band_count"),
                field_name="lsh_band_count",
            )
            overlap_ratio = (
                round(shared_band_count / lsh_band_count, 4)
                if lsh_band_count is not None and lsh_band_count > 0
                else None
            )
            strength_bucket = _lsh_candidate_strength_bucket(shared_band_count)
            if shared_band_count > 1:
                multi_band_candidate_pair_count += 1
            _increment_count(candidate_strength_counts, strength_bucket)
            profile["shared_lsh_band_count"] = shared_band_count
            profile["lsh_band_overlap_ratio"] = overlap_ratio
            profile["lsh_band_overlap_ratio_bucket"] = _ratio_bucket(overlap_ratio)
            profile["candidate_strength_bucket"] = strength_bucket
            profile["candidate_review_status"] = _lsh_candidate_review_status(
                shared_band_count=shared_band_count,
                lsh_band_count=lsh_band_count,
                bucket_truncated=candidate_bucket_truncated_count > 0,
            )
            candidate_profiles.append(profile)

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_CANDIDATE_PROFILE,
            "source": "generated_site_crawler_payload_lsh_bands",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "sampled_band_count": len(sampled_rows),
            "band_truncated": len(rows) > bounded_limit,
            "candidate_band_lookup_count": len(candidate_bucket_cache),
            "candidate_band_lookup_limit": bounded_limit,
            "candidate_band_lookup_truncated_count": candidate_bucket_truncated_count,
            "candidate_pair_count": len(candidate_pair_keys),
            "same_crawler_candidate_pair_count": same_crawler_candidate_pair_count,
            "cross_crawler_candidate_pair_count": cross_crawler_candidate_pair_count,
            "multi_band_candidate_pair_count": multi_band_candidate_pair_count,
            "candidate_strength_counts": dict(sorted(candidate_strength_counts.items())),
            "band_collision_counts": dict(sorted(band_collision_counts.items())),
            "candidate_profiles": candidate_profiles,
            "profile_policy": {
                "read_model": "bounded_recent_lsh_band_rows_plus_bounded_index_key_bucket_lookups",
                "candidate_generation_only": True,
                "candidate_verification_evidence_only": True,
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_lsh_band_rows_only",
                "bounded_lsh_band_key_bucket_lookups_only",
                "not_full_lsh_index_scan",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "candidate_generation_only",
                "band_collision_strength_only",
                "lsh_band_overlap_evidence_only",
                "not_similarity_verification",
                "not_payload_level_similarity_verification",
                "not_storage_skip_decision",
                "not_payload_delete_decision",
                "not_semantic_dedupe_runtime",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_lsh_similarity_verification_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        max_payload_bytes: int = DEFAULT_PAYLOAD_SIMILARITY_MAX_READ_BYTES,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        max_read_bytes = _bounded_payload_similarity_read_bytes(max_payload_bytes)
        candidate_profile = self.payload_lsh_candidate_profile(
            db,
            limit=bounded_limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
        if candidate_profile.get("source_status") == "skipped_removed_ledger":
            return _removed_payload_lsh_similarity_verification_profile(
                candidate_profile=candidate_profile,
                max_payload_bytes=max_read_bytes,
            )
        storage = build_artifact_storage()
        get_bytes = getattr(storage, "get_bytes", None)
        if not callable(get_bytes):
            raise ValueError("artifact storage backend must implement get_bytes")

        verified_profiles: list[dict[str, object]] = []
        verification_status_counts: dict[str, int] = {}
        similarity_bucket_counts: dict[str, int] = {}
        payload_read_count = 0
        payload_read_bytes = 0
        for candidate in candidate_profile.get("candidate_profiles", [])[:bounded_limit]:
            if not isinstance(candidate, dict):
                continue
            profile = _verify_lsh_candidate_payload_similarity(
                db,
                get_bytes=get_bytes,
                candidate=candidate,
                max_payload_bytes=max_read_bytes,
            )
            payload_read_count += int(profile.get("payload_read_count", 0))
            payload_read_bytes += int(profile.get("payload_read_bytes", 0))
            _increment_count(
                verification_status_counts,
                _low_cardinality_value(profile.get("verification_status"), fallback="unknown"),
            )
            _increment_count(
                similarity_bucket_counts,
                _low_cardinality_value(profile.get("similarity_bucket"), fallback="unknown"),
            )
            verified_profiles.append(profile)

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_PROFILE,
            "source": "generated_site_crawler_payload_lsh_bands_and_external_payload_objects",
            "limit": bounded_limit,
            "site_crawler_id_filter": candidate_profile.get("site_crawler_id_filter"),
            "generated_run_id_filter": candidate_profile.get("generated_run_id_filter"),
            "max_payload_bytes": max_read_bytes,
            "candidate_pair_count": candidate_profile.get("candidate_pair_count", 0),
            "verified_candidate_pair_count": len(verified_profiles),
            "payload_read_count": payload_read_count,
            "payload_read_bytes": payload_read_bytes,
            "verification_status_counts": dict(sorted(verification_status_counts.items())),
            "similarity_bucket_counts": dict(sorted(similarity_bucket_counts.items())),
            "candidate_profiles": verified_profiles,
            "candidate_source": {
                "profile": candidate_profile.get("profile"),
                "sampled_band_count": candidate_profile.get("sampled_band_count", 0),
                "candidate_band_lookup_count": candidate_profile.get("candidate_band_lookup_count", 0),
                "candidate_band_lookup_truncated_count": candidate_profile.get(
                    "candidate_band_lookup_truncated_count",
                    0,
                ),
                "multi_band_candidate_pair_count": candidate_profile.get("multi_band_candidate_pair_count", 0),
            },
            "profile_policy": {
                "read_model": "bounded_lsh_candidates_plus_bounded_external_payload_reads",
                "candidate_verification_evidence_only": True,
                "reads_payload_body": True,
                "returns_payload_body": False,
                "returns_payload_storage_key": False,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_lsh_candidate_pairs_only",
                "bounded_external_payload_reads_only",
                "payload_storage_key_not_returned",
                "payload_body_not_returned",
                "normalized_shingle_jaccard_only",
                "not_semantic_similarity",
                "not_embedding_similarity",
                "not_storage_skip_decision",
                "not_payload_delete_decision",
                "not_semantic_dedupe_runtime",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def record_payload_lsh_similarity_verifications(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        max_payload_bytes: int = DEFAULT_PAYLOAD_SIMILARITY_MAX_READ_BYTES,
    ) -> dict[str, object]:
        verification_profile = self.payload_lsh_similarity_verification_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            max_payload_bytes=max_payload_bytes,
        )
        if verification_profile.get("source_status") == "skipped_removed_ledger":
            return _removed_payload_lsh_similarity_verification_ledger_profile(
                verification_profile=verification_profile,
            )
        recorded_count = 0
        already_recorded_count = 0
        skipped_count = 0
        ledger_profiles: list[dict[str, object]] = []
        status_counts: dict[str, int] = {}
        for profile in verification_profile.get("candidate_profiles", []):
            if not isinstance(profile, dict):
                skipped_count += 1
                continue
            row = _similarity_verification_row_from_profile(
                profile,
                source_profile=str(verification_profile["profile"]),
                max_payload_bytes=int(verification_profile["max_payload_bytes"]),
            )
            if row is None:
                skipped_count += 1
                continue
            existing = (
                db.query(GeneratedSiteCrawlerPayloadSimilarityVerification)
                .filter(
                    GeneratedSiteCrawlerPayloadSimilarityVerification.verification_key
                    == row.verification_key
                )
                .one_or_none()
            )
            if existing is not None:
                already_recorded_count += 1
                ledger_profiles.append(_serialize_similarity_verification_ledger_row(existing))
                _increment_count(status_counts, getattr(existing, "verification_status", "unknown"))
                continue
            db.add(row)
            recorded_count += 1
            ledger_profiles.append(_serialize_similarity_verification_ledger_row(row))
            _increment_count(status_counts, row.verification_status)
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_LEDGER_PROFILE,
            "source": "generated_site_crawler_payload_similarity_verifications",
            "limit": verification_profile["limit"],
            "site_crawler_id_filter": verification_profile["site_crawler_id_filter"],
            "generated_run_id_filter": verification_profile["generated_run_id_filter"],
            "max_payload_bytes": verification_profile["max_payload_bytes"],
            "candidate_pair_count": verification_profile["candidate_pair_count"],
            "verified_candidate_pair_count": verification_profile["verified_candidate_pair_count"],
            "recorded_verification_count": recorded_count,
            "already_recorded_verification_count": already_recorded_count,
            "skipped_verification_count": skipped_count,
            "verification_status_counts": dict(sorted(status_counts.items())),
            "ledger_profiles": ledger_profiles,
            "ledger_policy": {
                "candidate_verification_evidence_only": True,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
                "returns_payload_body": False,
                "returns_payload_storage_key": False,
            },
            "limitations": [
                "bounded_similarity_verification_ledger_write",
                "candidate_verification_evidence_only",
                "payload_storage_key_not_returned",
                "payload_body_not_returned",
                "not_storage_skip_decision",
                "not_payload_delete_decision",
                "not_semantic_dedupe_runtime",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_similarity_storage_gate_preview(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        min_similarity_score: float = 0.9,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        score_threshold = _ratio(min_similarity_score, field_name="min_similarity_score")
        if _is_sqlalchemy_session(db):
            return _removed_payload_similarity_storage_gate_preview(
                limit=bounded_limit,
                site_crawler_id=crawler_filter,
                min_similarity_score=score_threshold,
            )
        query = db.query(GeneratedSiteCrawlerPayloadSimilarityVerification)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadSimilarityVerification.site_crawler_id == crawler_filter)
        rows = (
            query.order_by(
                GeneratedSiteCrawlerPayloadSimilarityVerification.created_at.desc(),
                GeneratedSiteCrawlerPayloadSimilarityVerification.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_rows = rows[:bounded_limit]
        candidate_profiles: list[dict[str, object]] = []
        verification_status_counts: dict[str, int] = {}
        similarity_bucket_counts: dict[str, int] = {}
        for row in sampled_rows:
            _increment_count(
                verification_status_counts,
                _low_cardinality_value(getattr(row, "verification_status", None), fallback="unknown"),
            )
            _increment_count(
                similarity_bucket_counts,
                _low_cardinality_value(getattr(row, "similarity_bucket", None), fallback="unknown"),
            )
            score = _optional_row_ratio(getattr(row, "similarity_score", None))
            if score is None or score < score_threshold:
                continue
            if getattr(row, "verification_status", None) not in {
                "verified_high_similarity",
                "verified_likely_similarity",
            }:
                continue
            candidate_profiles.append(
                _serialize_similarity_storage_gate_preview_row(
                    row,
                    min_similarity_score=score_threshold,
                )
            )
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_SIMILARITY_STORAGE_GATE_PREVIEW_PROFILE,
            "source": "generated_site_crawler_payload_similarity_verifications",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "min_similarity_score": score_threshold,
            "sampled_verification_count": len(sampled_rows),
            "verification_truncated": len(rows) > bounded_limit,
            "would_skip_payload_count": len(candidate_profiles),
            "verification_status_counts": dict(sorted(verification_status_counts.items())),
            "similarity_bucket_counts": dict(sorted(similarity_bucket_counts.items())),
            "candidate_profiles": candidate_profiles,
            "gate_policy": {
                "preview_only": True,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
                "requires_explicit_storage_policy_gate": True,
                "returns_payload_body": False,
                "returns_payload_storage_key": False,
            },
            "limitations": [
                "dry_run_only",
                "bounded_similarity_verification_rows_only",
                "not_payload_writer_gate",
                "not_storage_skip_decision",
                "not_payload_delete_decision",
                "payload_storage_key_not_returned",
                "payload_body_not_returned",
                "not_semantic_dedupe_runtime",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_field_similarity_candidate_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        query = db.query(GeneratedSiteCrawlerPayload)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        rows = (
            query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        payload_rows = rows[:bounded_limit]
        field_index: dict[tuple[str, str], list[tuple[GeneratedSiteCrawlerPayload, dict[str, object]]]] = {}
        field_evidence_source_counts: dict[str, int] = {}
        field_confidence_bucket_counts: dict[str, int] = {}
        field_value_length_bucket_counts: dict[str, int] = {}
        payloads_with_field_evidence = 0
        total_field_evidence_count = 0

        for row in payload_rows:
            fields = _payload_minimized_field_evidence_rows(row)
            if fields:
                payloads_with_field_evidence += 1
            total_field_evidence_count += len(fields)
            for field in fields:
                _increment_count(
                    field_evidence_source_counts,
                    _low_cardinality_value(field.get("evidence_source_bucket"), fallback="unknown"),
                )
                _increment_count(
                    field_confidence_bucket_counts,
                    _low_cardinality_value(field.get("confidence_bucket"), fallback="unknown"),
                )
                _increment_count(
                    field_value_length_bucket_counts,
                    _low_cardinality_value(field.get("value_length_bucket"), fallback="unknown"),
                )
                digest = field.get("value_digest_prefix")
                field_hash = field.get("field_name_hash_prefix")
                if not digest or not field_hash:
                    continue
                key = (str(field_hash), str(digest))
                field_index.setdefault(key, []).append((row, field))

        pair_map: dict[tuple[int | None, int | None], dict[str, object]] = {}
        for (_field_hash, _digest), matches in field_index.items():
            for index, (row, field) in enumerate(matches):
                for candidate, candidate_field in matches[index + 1 :]:
                    payload_id = getattr(row, "id", None)
                    candidate_payload_id = getattr(candidate, "id", None)
                    if payload_id == candidate_payload_id:
                        continue
                    pair_key = tuple(sorted((payload_id, candidate_payload_id), key=lambda value: value or 0))
                    pair = pair_map.setdefault(
                        pair_key,
                        {
                            "payload_id": pair_key[0],
                            "candidate_payload_id": pair_key[1],
                            "site_crawler_id": getattr(row, "site_crawler_id", None),
                            "candidate_site_crawler_id": getattr(candidate, "site_crawler_id", None),
                            "same_crawler": getattr(row, "site_crawler_id", None)
                            == getattr(candidate, "site_crawler_id", None),
                            "shared_field_digest_count": 0,
                            "shared_fields": [],
                        },
                    )
                    pair["shared_field_digest_count"] = int(pair["shared_field_digest_count"]) + 1
                    shared_fields = pair["shared_fields"]
                    if isinstance(shared_fields, list) and len(shared_fields) < 10:
                        shared_fields.append(_serialize_shared_field_similarity_evidence(field, candidate_field))

        candidate_profiles = [
            _finalize_field_similarity_candidate_profile(pair)
            for pair in sorted(
                pair_map.values(),
                key=lambda item: (
                    -int(item.get("shared_field_digest_count", 0)),
                    item.get("payload_id") or 0,
                    item.get("candidate_payload_id") or 0,
                ),
            )[:bounded_limit]
        ]
        same_crawler_count = sum(1 for profile in candidate_profiles if profile.get("same_crawler") is True)
        cross_crawler_count = sum(1 for profile in candidate_profiles if profile.get("same_crawler") is False)
        field_match_count = sum(int(profile.get("shared_field_digest_count", 0)) for profile in candidate_profiles)
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_FIELD_SIMILARITY_CANDIDATE_PROFILE,
            "source": "generated_site_crawler_payloads_minimized_field_evidence",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "sampled_payload_count": len(payload_rows),
            "payload_truncated": len(rows) > bounded_limit,
            "payloads_with_field_evidence_count": payloads_with_field_evidence,
            "field_evidence_count": total_field_evidence_count,
            "field_digest_bucket_count": len(field_index),
            "field_match_count": field_match_count,
            "candidate_pair_count": len(candidate_profiles),
            "same_crawler_candidate_pair_count": same_crawler_count,
            "cross_crawler_candidate_pair_count": cross_crawler_count,
            "field_evidence_source_counts": dict(sorted(field_evidence_source_counts.items())),
            "field_confidence_bucket_counts": dict(sorted(field_confidence_bucket_counts.items())),
            "field_value_length_bucket_counts": dict(sorted(field_value_length_bucket_counts.items())),
            "candidate_profiles": candidate_profiles,
            "profile_policy": {
                "candidate_generation_only": True,
                "read_model": "bounded_recent_payload_ledger_minimized_field_evidence",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "returns_raw_field_value": False,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_payload_rows_only",
                "minimized_field_evidence_only",
                "field_value_digest_prefix_match_only",
                "not_payload_body_reader",
                "not_semantic_similarity",
                "not_embedding_similarity",
                "not_payload_writer_gate",
                "not_storage_skip_decision",
                "payload_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def payload_field_similarity_storage_gate_preview(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_shared_field_digest_count: int = 2,
        include_cross_crawler: bool = False,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        min_shared_count = _bounded_min_shared_field_digest_count(min_shared_field_digest_count)
        candidate_profile = self.payload_field_similarity_candidate_profile(
            db,
            limit=bounded_limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
        candidate_profiles: list[dict[str, object]] = []
        skipped_cross_crawler_candidate_count = 0
        below_threshold_candidate_count = 0
        strength_bucket_counts: dict[str, int] = {}
        for candidate in candidate_profile.get("candidate_profiles", []):
            if not isinstance(candidate, dict):
                continue
            _increment_count(
                strength_bucket_counts,
                _low_cardinality_value(candidate.get("field_similarity_strength_bucket"), fallback="unknown"),
            )
            if candidate.get("same_crawler") is False and not include_cross_crawler:
                skipped_cross_crawler_candidate_count += 1
                continue
            shared_count = _optional_non_negative_row_int(candidate.get("shared_field_digest_count")) or 0
            if shared_count < min_shared_count:
                below_threshold_candidate_count += 1
                continue
            candidate_profiles.append(
                _serialize_field_similarity_storage_gate_preview_row(
                    candidate,
                    min_shared_field_digest_count=min_shared_count,
                    include_cross_crawler=include_cross_crawler,
                )
            )
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_FIELD_SIMILARITY_STORAGE_GATE_PREVIEW_PROFILE,
            "source": "generated_site_crawler_payloads_minimized_field_evidence",
            "limit": bounded_limit,
            "site_crawler_id_filter": candidate_profile.get("site_crawler_id_filter"),
            "generated_run_id_filter": candidate_profile.get("generated_run_id_filter"),
            "min_shared_field_digest_count": min_shared_count,
            "include_cross_crawler": bool(include_cross_crawler),
            "candidate_source": {
                "profile": candidate_profile.get("profile"),
                "sampled_payload_count": candidate_profile.get("sampled_payload_count"),
                "payload_truncated": candidate_profile.get("payload_truncated"),
                "candidate_pair_count": candidate_profile.get("candidate_pair_count"),
                "same_crawler_candidate_pair_count": candidate_profile.get("same_crawler_candidate_pair_count"),
                "cross_crawler_candidate_pair_count": candidate_profile.get("cross_crawler_candidate_pair_count"),
            },
            "sampled_candidate_pair_count": len(candidate_profile.get("candidate_profiles", [])),
            "would_skip_payload_count": len(candidate_profiles),
            "below_threshold_candidate_count": below_threshold_candidate_count,
            "skipped_cross_crawler_candidate_count": skipped_cross_crawler_candidate_count,
            "field_similarity_strength_counts": dict(sorted(strength_bucket_counts.items())),
            "candidate_profiles": candidate_profiles,
            "gate_policy": {
                "preview_only": True,
                "candidate_generation_only": True,
                "storage_skip_decision": False,
                "payload_delete_decision": False,
                "requires_explicit_storage_policy_gate": True,
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "returns_raw_field_value": False,
                "cross_crawler_preview_enabled": bool(include_cross_crawler),
            },
            "limitations": [
                "dry_run_only",
                "bounded_field_similarity_candidate_pairs_only",
                "minimized_field_evidence_only",
                "field_value_digest_prefix_match_only",
                "not_payload_writer_gate",
                "not_storage_skip_decision",
                "not_payload_delete_decision",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_field_values_not_returned",
                "not_semantic_similarity",
                "not_embedding_similarity",
            ],
        }

    def payload_quality_trend_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        crawler = None
        if crawler_filter is not None:
            crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_filter).one_or_none()

        query = db.query(GeneratedSiteCrawlerPayload)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        rows = (
            query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        payload_rows = rows[:bounded_limit]

        expected_schema_version = _expected_schema_version(crawler)
        expected_selector_version = _expected_selector_version(crawler)
        max_template_noise_ratio = _expected_template_noise_ratio(crawler)
        overall = _new_payload_quality_bucket("overall")
        run_buckets: dict[str, dict[str, object]] = {}
        day_buckets: dict[str, dict[str, object]] = {}
        payload_profiles: list[dict[str, object]] = []

        for row in payload_rows:
            run_key = _payload_quality_run_key(getattr(row, "generated_run_id", None))
            day_key = _payload_quality_day_key(getattr(row, "created_at", None))
            run_bucket = run_buckets.setdefault(run_key, _new_payload_quality_bucket(run_key))
            day_bucket = day_buckets.setdefault(day_key, _new_payload_quality_bucket(day_key))
            _add_payload_quality_observation(
                overall,
                row,
                expected_schema_version=expected_schema_version,
                expected_selector_version=expected_selector_version,
                max_template_noise_ratio=max_template_noise_ratio,
            )
            _add_payload_quality_observation(
                run_bucket,
                row,
                expected_schema_version=expected_schema_version,
                expected_selector_version=expected_selector_version,
                max_template_noise_ratio=max_template_noise_ratio,
            )
            _add_payload_quality_observation(
                day_bucket,
                row,
                expected_schema_version=expected_schema_version,
                expected_selector_version=expected_selector_version,
                max_template_noise_ratio=max_template_noise_ratio,
            )
            payload_profiles.append(
                _serialize_payload_quality_trend_row(
                    row,
                    expected_schema_version=expected_schema_version,
                    expected_selector_version=expected_selector_version,
                    max_template_noise_ratio=max_template_noise_ratio,
                )
            )

        overall_profile = _finalize_payload_quality_bucket(overall)
        quality_findings = _payload_quality_findings(overall_profile)
        if crawler_filter is not None and crawler is None:
            quality_findings.append("site_crawler_not_found")
        trend_status = "insufficient_payload_evidence"
        if payload_rows:
            trend_status = "quality_pressure_observed" if quality_findings else "quality_pressure_not_observed"

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_TREND_PROFILE,
            "source": "generated_site_crawlers_and_generated_site_crawler_payloads",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "site_crawler_found": crawler is not None if crawler_filter is not None else None,
            "sampled_payload_count": len(payload_rows),
            "payload_truncated": len(rows) > bounded_limit,
            "quality_trend": {
                "status": trend_status,
                "findings": quality_findings,
                "expected_schema_version": expected_schema_version,
                "expected_selector_version": expected_selector_version,
                "max_template_noise_ratio": max_template_noise_ratio,
                **overall_profile,
            },
            "run_profiles": [
                _finalize_payload_quality_bucket(bucket)
                for _key, bucket in sorted(run_buckets.items())
            ],
            "day_profiles": [
                _finalize_payload_quality_bucket(bucket)
                for _key, bucket in sorted(day_buckets.items(), reverse=True)
            ],
            "payload_profiles": payload_profiles,
            "profile_policy": {
                "read_model": "bounded_recent_payload_ledger_rows",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "aggregation_levels": ["overall", "generated_run_id", "created_day"],
                "enforces_alerting": False,
                "enforces_repair": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_payload_rows_only",
                "not_full_ledger_scan",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "not_long_term_quality_store",
                "not_alerting_rule_engine",
                "not_payload_schema_migration",
                "not_selector_repair_controller",
                "not_crawler_execution",
                "not_auto_repair_controller",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_quality_alert_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
    ) -> dict[str, object]:
        minimum_payload_count = _required_positive_int(min_payload_count, field_name="min_payload_count")
        trend_profile = self.payload_quality_trend_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
        )
        quality_trend = trend_profile["quality_trend"]
        alerts = _payload_quality_alerts(
            quality_trend,
            min_payload_count=minimum_payload_count,
        )
        alert_counts: dict[str, int] = {}
        for alert in alerts:
            _increment_count(alert_counts, str(alert["severity"]))
        if int(quality_trend.get("payload_count", 0) or 0) < minimum_payload_count:
            alert_status = "insufficient_evidence"
        elif any(alert["severity"] == "critical" for alert in alerts):
            alert_status = "critical"
        elif any(alert["severity"] == "warning" for alert in alerts):
            alert_status = "warning"
        else:
            alert_status = "ok"
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_PROFILE,
            "source": "generated_site_crawler_payload_quality_trend_profile",
            "limit": trend_profile["limit"],
            "site_crawler_id_filter": trend_profile["site_crawler_id_filter"],
            "generated_run_id_filter": trend_profile["generated_run_id_filter"],
            "sampled_payload_count": trend_profile["sampled_payload_count"],
            "payload_truncated": trend_profile["payload_truncated"],
            "alert_status": alert_status,
            "alert_counts": dict(sorted(alert_counts.items())),
            "alerts": alerts,
            "quality_trend_summary": {
                "payload_count": quality_trend.get("payload_count"),
                "stored_payload_rate": quality_trend.get("stored_payload_rate"),
                "rejected_payload_rate": quality_trend.get("rejected_payload_rate"),
                "skipped_payload_rate": quality_trend.get("skipped_payload_rate"),
                "schema_missing_count": quality_trend.get("schema_missing_count"),
                "schema_mismatch_count": quality_trend.get("schema_mismatch_count"),
                "selector_missing_count": quality_trend.get("selector_missing_count"),
                "selector_mismatch_count": quality_trend.get("selector_mismatch_count"),
                "template_noise_over_policy_count": quality_trend.get("template_noise_over_policy_count"),
                "duplicate_signature_skipped_count": quality_trend.get("duplicate_signature_skipped_count"),
            },
            "thresholds": _payload_quality_alert_thresholds(min_payload_count=minimum_payload_count),
            "profile_policy": {
                "read_model": "bounded_recent_payload_quality_trend_profile",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "writes_alert_rows": False,
                "sends_notifications": False,
            },
            "limitations": [
                "read_only_alert_profile",
                "derived_from_payload_quality_trend_profile",
                "bounded_recent_payload_rows_only",
                "not_long_term_quality_store",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_quality_runbook_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
    ) -> dict[str, object]:
        alert_profile = self.payload_quality_alert_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
        actions = _payload_quality_runbook_actions(alert_profile)
        action_counts: dict[str, int] = {}
        for action in actions:
            _increment_count(action_counts, str(action.get("severity") or "unknown"))
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_RUNBOOK_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_profile",
            "limit": alert_profile.get("limit"),
            "site_crawler_id_filter": alert_profile.get("site_crawler_id_filter"),
            "generated_run_id_filter": alert_profile.get("generated_run_id_filter"),
            "sampled_payload_count": alert_profile.get("sampled_payload_count"),
            "runbook_status": alert_profile.get("alert_status"),
            "alert_counts": alert_profile.get("alert_counts"),
            "recommended_action_count": len(actions),
            "action_counts": dict(sorted(action_counts.items())),
            "recommended_actions": actions,
            "quality_alert_summary": {
                "alert_status": alert_profile.get("alert_status"),
                "alerts": alert_profile.get("alerts"),
                "quality_trend_summary": alert_profile.get("quality_trend_summary"),
                "thresholds": alert_profile.get("thresholds"),
            },
            "automation_policy": {
                "auto_remediation": False,
                "writes_alert_rows": False,
                "sends_notifications": False,
                "runs_selector_repair": False,
                "changes_storage_policy": False,
            },
            "profile_policy": {
                "read_model": "payload_quality_alert_profile",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "operator_guidance_only": True,
            },
            "limitations": [
                "payload_quality_runbook_profile",
                "derived_from_payload_quality_alert_profile",
                "metadata_only_runbook_profile",
                "not_long_term_quality_store",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_on_call_rotation",
                "not_secret_manager",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_quality_prometheus_metrics(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
    ) -> dict[str, object]:
        runbook_profile = self.payload_quality_runbook_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
        text = _payload_quality_prometheus_metrics_text(runbook_profile)
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_PROMETHEUS_METRICS_PROFILE,
            "source": "generated_site_crawler_payload_quality_runbook_profile",
            "content_type": "text/plain; version=0.0.4; charset=utf-8",
            "metrics_format": "prometheus_text_0_0_4",
            "metrics_text": text,
            "line_count": len(text.splitlines()),
            "site_crawler_id_filter": runbook_profile.get("site_crawler_id_filter"),
            "generated_run_id_filter": runbook_profile.get("generated_run_id_filter"),
            "sampled_payload_count": runbook_profile.get("sampled_payload_count"),
            "runbook_status": runbook_profile.get("runbook_status"),
            "recommended_action_count": runbook_profile.get("recommended_action_count"),
            "profile_policy": {
                "read_model": "payload_quality_runbook_profile",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "metrics_low_cardinality": True,
                "sends_notifications": False,
                "writes_alert_rows": False,
                "auto_remediation": False,
            },
            "limitations": [
                "payload_quality_prometheus_metrics",
                "minimal_prometheus_text_snapshot",
                "derived_from_payload_quality_runbook_profile",
                "low_cardinality_metrics_only",
                "not_prometheus_rule_engine",
                "not_opentelemetry_exporter",
                "not_notification_delivery",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_quality_prometheus_alert_rules(self) -> dict[str, object]:
        text = _payload_quality_prometheus_alert_rules_text()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_PROMETHEUS_ALERT_RULES_PROFILE,
            "source": "generated_site_crawler_payload_quality_prometheus_metrics",
            "content_type": "application/yaml; charset=utf-8",
            "rules_format": "prometheus_alert_rule_template",
            "rules_text": text,
            "line_count": len(text.splitlines()),
            "referenced_metrics": [
                "webarchiver_generated_site_crawler_payload_quality_runbook_status",
                "webarchiver_generated_site_crawler_payload_quality_sampled_payload_count",
                "webarchiver_generated_site_crawler_payload_quality_recommended_action_count",
            ],
            "runbook": "GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
            "profile_policy": {
                "reads_database": False,
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "sends_notifications": False,
                "writes_alert_rows": False,
                "auto_remediation": False,
            },
            "limitations": [
                "payload_quality_prometheus_alert_rule_template",
                "derived_from_payload_quality_prometheus_metrics",
                "not_prometheus_rule_engine",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_opentelemetry_exporter",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def payload_quality_webhook_payload_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
        min_status: str = "warning",
    ) -> dict[str, object]:
        runbook_profile = self.payload_quality_runbook_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
        )
        payload = _payload_quality_webhook_payload(runbook_profile, min_status=min_status)
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_WEBHOOK_PAYLOAD_PROFILE,
            "source": "generated_site_crawler_payload_quality_runbook_profile",
            "notification_mode": "payload_preview_only",
            "delivery_recommended": payload["delivery_recommended"],
            "min_status": payload["min_status"],
            "payload": payload,
            "profile_policy": {
                "read_model": "payload_quality_runbook_profile",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "accepts_webhook_url": False,
                "sends_notifications": False,
                "writes_notification_rows": False,
                "auto_remediation": False,
            },
            "limitations": [
                "payload_quality_webhook_payload_profile",
                "low_cardinality_notification_payload",
                "payload_preview_only",
                "derived_from_payload_quality_runbook_profile",
                "not_webhook_sender",
                "not_notification_retry_queue",
                "not_delivery_ledger",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def enqueue_payload_quality_alert_notification(
        self,
        db: Session,
        *,
        target_key: str = "default",
        target_endpoint_hash_prefix: str | None = None,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
        min_status: str = "warning",
        max_attempts: int = 3,
        now: datetime | None = None,
    ) -> dict[str, object]:
        enqueue_now = now or datetime.now(UTC)
        target_key_text = _required_text(target_key, field_name="target_key", max_length=96)
        endpoint_hash = _optional_plain_hash_prefix(target_endpoint_hash_prefix, field_name="target_endpoint_hash_prefix")
        if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        payload_profile = self.payload_quality_webhook_payload_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
            min_status=min_status,
        )
        payload = payload_profile["payload"]
        if not payload.get("delivery_recommended"):
            return _payload_quality_alert_notification_enqueue_response(
                enqueue_result="skipped_below_threshold",
                row=None,
                target_key=target_key_text,
                target_endpoint_hash_prefix=endpoint_hash,
                payload=payload,
            )
        notification_key = _payload_quality_alert_notification_key(
            target_key=target_key_text,
            min_status=str(payload.get("min_status") or "warning"),
            alert_status=str(payload.get("alert_status") or "unknown"),
            action_count=_int_profile_value(payload.get("recommended_action_count")),
            now=enqueue_now,
        )
        if _is_sqlalchemy_session(db):
            result = _payload_quality_alert_notification_enqueue_response(
                enqueue_result="skipped_removed_queue",
                row=None,
                target_key=target_key_text,
                target_endpoint_hash_prefix=endpoint_hash,
                payload=payload,
            )
            result["notification_key_hash_prefix"] = _stable_hash_prefix(notification_key)
            result["queue_table"] = None
            result["removed_table"] = "generated_site_crawler_payload_quality_alert_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["durable_notification_queue"] = False
            result["execution_policy"]["delivery_ledger"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "payload_quality_alert_notification_queue_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result
        existing = (
            db.query(GeneratedSiteCrawlerPayloadQualityAlertNotification)
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.notification_key == notification_key)
            .one_or_none()
        )
        if existing is not None:
            return _payload_quality_alert_notification_enqueue_response(
                enqueue_result="skipped_existing_notification",
                row=existing,
                target_key=target_key_text,
                target_endpoint_hash_prefix=endpoint_hash,
                payload=payload,
            )
        row = GeneratedSiteCrawlerPayloadQualityAlertNotification(
            notification_key=notification_key,
            target_key=target_key_text,
            target_endpoint_hash_prefix=endpoint_hash,
            notification_kind="generated_site_crawler_payload_quality",
            status="pending",
            min_status=str(payload.get("min_status") or "warning"),
            alert_status=str(payload.get("alert_status") or "unknown"),
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=enqueue_now,
            payload_json=payload,
            delivery_json={
                "profile": "generated-site-crawler-payload-quality-alert-notification-delivery-metadata-v1",
                "target_endpoint_hash_prefix": endpoint_hash,
                "webhook_url_persisted": False,
                "created_from_payload_profile": payload_profile.get("profile"),
            },
        )
        db.add(row)
        db.flush()
        return _payload_quality_alert_notification_enqueue_response(
            enqueue_result="enqueued",
            row=row,
            target_key=target_key_text,
            target_endpoint_hash_prefix=endpoint_hash,
            payload=payload,
        )

    def payload_quality_alert_notification_queue_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        target_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        target_key_text = _optional_text(target_key, field_name="target_key", max_length=96)
        profile_now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            return _removed_payload_quality_alert_notification_queue_profile(
                limit=bounded_limit,
                target_key=target_key_text,
                now=profile_now,
            )
        query = db.query(GeneratedSiteCrawlerPayloadQualityAlertNotification)
        if target_key_text is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.target_key == target_key_text)
        rows = (
            query.order_by(
                GeneratedSiteCrawlerPayloadQualityAlertNotification.next_attempt_at.asc(),
                GeneratedSiteCrawlerPayloadQualityAlertNotification.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sample_rows = rows[:bounded_limit]
        status_counts: dict[str, int] = {}
        alert_status_counts: dict[str, int] = {}
        error_kind_counts: dict[str, int] = {}
        http_status_counts: dict[str, int] = {}
        pending_due_count = 0
        pending_delayed_count = 0
        retry_pending_count = 0
        claimed_active_count = 0
        claimed_expired_count = 0
        sent_count = 0
        failed_count = 0
        oldest_due_age_seconds: int | None = None
        oldest_expired_claim_age_seconds: int | None = None
        notification_profiles: list[dict[str, object]] = []
        for row in sample_rows:
            status = _low_cardinality_value(getattr(row, "status", None), fallback="unknown")
            _increment_count(status_counts, status)
            _increment_count(
                alert_status_counts,
                _low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
            )
            error_kind = _optional_text(getattr(row, "last_error_kind", None), field_name="last_error_kind", max_length=120)
            if error_kind is not None:
                _increment_count(error_kind_counts, error_kind)
            http_status = getattr(row, "last_http_status", None)
            if isinstance(http_status, int) and not isinstance(http_status, bool):
                _increment_count(http_status_counts, str(http_status))

            attempt_count = _int_profile_value(getattr(row, "attempt_count", 0))
            next_attempt_at = getattr(row, "next_attempt_at", None)
            seconds_until_next_attempt = None
            due_lag_seconds = None
            if isinstance(next_attempt_at, datetime):
                seconds_until_next_attempt = int((next_attempt_at - profile_now).total_seconds())
                if status == "pending":
                    if next_attempt_at <= profile_now:
                        pending_due_count += 1
                        due_lag_seconds = max(0, int((profile_now - next_attempt_at).total_seconds()))
                        oldest_due_age_seconds = max(oldest_due_age_seconds or 0, due_lag_seconds)
                    else:
                        pending_delayed_count += 1
                    if attempt_count > 0:
                        retry_pending_count += 1
            elif status == "pending":
                pending_delayed_count += 1

            lease_expires_at = getattr(row, "lease_expires_at", None)
            seconds_until_lease_expires = None
            expired_claim_age_seconds = None
            if status == "claimed" and isinstance(lease_expires_at, datetime):
                seconds_until_lease_expires = int((lease_expires_at - profile_now).total_seconds())
                if lease_expires_at <= profile_now:
                    claimed_expired_count += 1
                    expired_claim_age_seconds = max(0, int((profile_now - lease_expires_at).total_seconds()))
                    oldest_expired_claim_age_seconds = max(
                        oldest_expired_claim_age_seconds or 0,
                        expired_claim_age_seconds,
                    )
                else:
                    claimed_active_count += 1
            elif status == "claimed":
                claimed_expired_count += 1

            if status == "sent":
                sent_count += 1
            elif status == "failed":
                failed_count += 1

            notification_profile = _serialize_payload_quality_alert_notification(row)
            notification_profile.update(
                {
                    "seconds_until_next_attempt": seconds_until_next_attempt,
                    "due_lag_seconds": due_lag_seconds,
                    "seconds_until_lease_expires": seconds_until_lease_expires,
                    "expired_claim_age_seconds": expired_claim_age_seconds,
                    "last_http_status": http_status if isinstance(http_status, int) and not isinstance(http_status, bool) else None,
                    "webhook_url_returned": False,
                    "claim_token_returned": False,
                    "payload_body_returned": False,
                }
            )
            notification_profiles.append(notification_profile)
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "as_of": profile_now.isoformat(),
            "limit": bounded_limit,
            "target_key_filter": target_key_text,
            "notification_count": len(sample_rows),
            "notification_truncated": len(rows) > bounded_limit,
            "status_counts": dict(sorted(status_counts.items())),
            "alert_status_counts": dict(sorted(alert_status_counts.items())),
            "error_kind_counts": dict(sorted(error_kind_counts.items())),
            "http_status_counts": dict(sorted(http_status_counts.items())),
            "delivery_summary": {
                "pending_due_count": pending_due_count,
                "pending_delayed_count": pending_delayed_count,
                "retry_pending_count": retry_pending_count,
                "claimed_active_count": claimed_active_count,
                "claimed_expired_count": claimed_expired_count,
                "sent_count": sent_count,
                "failed_count": failed_count,
                "oldest_due_age_seconds": oldest_due_age_seconds,
                "oldest_expired_claim_age_seconds": oldest_expired_claim_age_seconds,
            },
            "notifications": notification_profiles,
            "profile_policy": {
                "metadata_only_notification_queue_sample": True,
                "bounded_lag_summary": True,
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "returns_webhook_url": False,
                "returns_claim_token": False,
                "sends_notifications": False,
            },
            "limitations": [
                "bounded_payload_quality_alert_notification_queue_profile",
                "metadata_only_notification_queue_sample",
                "metadata_only_notification_lag_summary",
                "raw_webhook_urls_not_returned",
                "claim_tokens_not_returned",
                "not_notification_delivery",
                "not_secret_manager",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def payload_quality_alert_notification_queue_alert_profile(
        self,
        db: Session,
        *,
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
        now: datetime | None = None,
    ) -> dict[str, object]:
        thresholds = {
            "pending_due_warning_threshold": pending_due_warning_threshold,
            "pending_due_critical_threshold": pending_due_critical_threshold,
            "oldest_due_age_warning_seconds": oldest_due_age_warning_seconds,
            "oldest_due_age_critical_seconds": oldest_due_age_critical_seconds,
            "retry_pending_warning_threshold": retry_pending_warning_threshold,
            "retry_pending_critical_threshold": retry_pending_critical_threshold,
            "claimed_expired_warning_threshold": claimed_expired_warning_threshold,
            "claimed_expired_critical_threshold": claimed_expired_critical_threshold,
            "failed_warning_threshold": failed_warning_threshold,
            "failed_critical_threshold": failed_critical_threshold,
        }
        for name, value in thresholds.items():
            _validate_alert_threshold(value, name=name)
        for warning_name, critical_name in (
            ("pending_due_warning_threshold", "pending_due_critical_threshold"),
            ("oldest_due_age_warning_seconds", "oldest_due_age_critical_seconds"),
            ("retry_pending_warning_threshold", "retry_pending_critical_threshold"),
            ("claimed_expired_warning_threshold", "claimed_expired_critical_threshold"),
            ("failed_warning_threshold", "failed_critical_threshold"),
        ):
            if thresholds[warning_name] > thresholds[critical_name]:
                raise ValueError(f"{warning_name} must be <= {critical_name}")

        queue_profile = self.payload_quality_alert_notification_queue_profile(
            db,
            limit=limit,
            target_key=target_key,
            now=now,
        )
        delivery_summary = queue_profile["delivery_summary"]
        assert isinstance(delivery_summary, dict)
        alert_specs = [
            (
                "pending_due_notifications",
                int(delivery_summary.get("pending_due_count") or 0),
                pending_due_warning_threshold,
                pending_due_critical_threshold,
            ),
            (
                "oldest_due_age_seconds",
                int(delivery_summary.get("oldest_due_age_seconds") or 0),
                oldest_due_age_warning_seconds,
                oldest_due_age_critical_seconds,
            ),
            (
                "retry_pending_notifications",
                int(delivery_summary.get("retry_pending_count") or 0),
                retry_pending_warning_threshold,
                retry_pending_critical_threshold,
            ),
            (
                "claimed_expired_notifications",
                int(delivery_summary.get("claimed_expired_count") or 0),
                claimed_expired_warning_threshold,
                claimed_expired_critical_threshold,
            ),
            (
                "failed_notifications",
                int(delivery_summary.get("failed_count") or 0),
                failed_warning_threshold,
                failed_critical_threshold,
            ),
        ]
        alerts: list[dict[str, object]] = []
        severity_order = {"ok": 0, "warning": 1, "critical": 2}
        alert_status = "ok"
        alert_counts = {"ok": 0, "warning": 0, "critical": 0}
        for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
            severity = _severity_for_thresholds(
                observed_value,
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
            )
            alert_counts[severity] += 1
            if severity_order[severity] > severity_order[alert_status]:
                alert_status = severity
            alerts.append(
                {
                    "alert_name": alert_name,
                    "severity": severity,
                    "observed_value": observed_value,
                    "warning_threshold": warning_threshold,
                    "critical_threshold": critical_threshold,
                    "source": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_PROFILE,
                }
            )

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_ALERT_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "as_of": queue_profile["as_of"],
            "target_key_filter": queue_profile["target_key_filter"],
            "alert_status": alert_status,
            "alert_counts": alert_counts,
            "alerts": alerts,
            "thresholds": thresholds,
            "notification_count": queue_profile["notification_count"],
            "notification_truncated": queue_profile["notification_truncated"],
            "status_counts": queue_profile["status_counts"],
            "alert_status_counts": queue_profile["alert_status_counts"],
            "error_kind_counts": queue_profile["error_kind_counts"],
            "http_status_counts": queue_profile["http_status_counts"],
            "delivery_summary": delivery_summary,
            "execution_policy": {
                "metadata_only": True,
                "bounded_notification_queue_sample": True,
                "derived_from_queue_profile": True,
                "payload_body_read": False,
                "webhook_url_returned": False,
                "claim_token_returned": False,
                "notification_delivery": False,
                "queue_mutation": False,
            },
            "limitations": [
                "bounded_payload_quality_alert_notification_queue_alert_profile",
                "derived_from_payload_quality_alert_notification_queue_profile",
                "metadata_only_notification_lag_summary",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_full_queue_scan",
                "not_worker_liveness_probe",
                "not_secret_manager",
                "raw_webhook_urls_not_returned",
                "claim_tokens_not_returned",
                "payload_body_not_returned",
            ],
        }

    def claim_next_payload_quality_alert_notification(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        target_key_text = _optional_text(target_key, field_name="target_key", max_length=96)
        if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
            raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
        claim_now = now or datetime.now(UTC)
        lease_expires_at = claim_now + timedelta(seconds=visibility_timeout_seconds)
        if _is_sqlalchemy_session(db):
            result = _payload_quality_alert_notification_claim_response(
                row=None,
                claim_next_result="skipped_removed_queue",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
            result["removed_table"] = "generated_site_crawler_payload_quality_alert_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["notification_claim_next"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "payload_quality_alert_notification_queue_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result
        query = (
            db.query(GeneratedSiteCrawlerPayloadQualityAlertNotification)
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.status == "pending")
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.next_attempt_at <= claim_now)
        )
        if target_key_text is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.target_key == target_key_text)
        rows = list(
            query.order_by(
                GeneratedSiteCrawlerPayloadQualityAlertNotification.next_attempt_at.asc(),
                GeneratedSiteCrawlerPayloadQualityAlertNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .all()
        )
        rows = [
            row
            for row in rows
            if getattr(row, "status", None) == "pending"
            and isinstance(getattr(row, "next_attempt_at", None), datetime)
            and getattr(row, "next_attempt_at") <= claim_now
            and (target_key_text is None or getattr(row, "target_key", None) == target_key_text)
        ]
        row = rows[0] if rows else None
        if row is None:
            return _payload_quality_alert_notification_claim_response(
                row=None,
                claim_next_result="no_pending_notification",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        worker_hash_prefix = _stable_hash_prefix(normalized_worker_id)
        row.status = "claimed"
        row.claimed_by = normalized_worker_id
        row.claimed_by_hash_prefix = worker_hash_prefix
        row.claim_token_hash = claim_token_hash
        row.claim_token_hash_prefix = claim_token_hash[:16]
        row.claimed_at = claim_now
        row.lease_expires_at = lease_expires_at
        delivery_json = getattr(row, "delivery_json", None) if isinstance(getattr(row, "delivery_json", None), dict) else {}
        claim_attempt_count = _int_profile_value(delivery_json.get("claim_attempt_count")) + 1
        delivery_json["claim_attempt_count"] = claim_attempt_count
        delivery_json["active_claim"] = {
            "profile": "generated-site-crawler-payload-quality-alert-notification-claim-v1",
            "worker_id_hash_prefix": worker_hash_prefix,
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claimed_at": claim_now.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "claim_attempt_count": claim_attempt_count,
            "claim_token_returned_once": True,
            "raw_webhook_url_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        return _payload_quality_alert_notification_claim_response(
            row=row,
            claim_next_result="claimed",
            worker_id=normalized_worker_id,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash[:16],
            claimed_at=claim_now,
            lease_expires_at=lease_expires_at,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    def reclaim_expired_payload_quality_alert_notification_claims(
        self,
        db: Session,
        *,
        limit: int = 20,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        reclaim_now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_RECLAIM_PROFILE,
                "source": "generated_site_crawler_payload_quality_webhook_payload_profile",
                "queue_table": None,
                "removed_table": "generated_site_crawler_payload_quality_alert_notifications",
                "removed_queue_table_query": False,
                "queue_status": "skipped_removed_queue",
                "limit": bounded_limit,
                "reclaimed_count": 0,
                "failed_count": 0,
                "processed_count": 0,
                "retry_delay_seconds": retry_delay_seconds,
                "notifications": [],
                "execution_policy": {
                    "expired_claim_reclaim": False,
                    "removed_queue_table_query": False,
                    "raw_claim_token_returned": False,
                    "raw_claim_token_persisted": False,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "notification_delivery_performed": False,
                    "payload_bytes_read": False,
                },
                "limitations": [
                    "payload_quality_alert_notification_expired_claim_reclaim",
                    "payload_quality_alert_notification_queue_removed",
                    "no_persisted_notification_queue_rows",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_on_call_rotation",
                    "not_auto_repair_controller",
                    "raw_webhook_urls_not_returned",
                    "payload_storage_key_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        rows = list(
            db.query(GeneratedSiteCrawlerPayloadQualityAlertNotification)
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.status == "claimed")
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.lease_expires_at <= reclaim_now)
            .order_by(
                GeneratedSiteCrawlerPayloadQualityAlertNotification.lease_expires_at.asc(),
                GeneratedSiteCrawlerPayloadQualityAlertNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(bounded_limit)
            .all()
        )
        reclaimed_count = 0
        failed_count = 0
        reclaimed_rows: list[GeneratedSiteCrawlerPayloadQualityAlertNotification] = []
        for row in rows:
            delivery_json = getattr(row, "delivery_json", None) if isinstance(getattr(row, "delivery_json", None), dict) else {}
            claim_attempt_count = _int_profile_value(delivery_json.get("claim_attempt_count"))
            previous_claim = {
                "worker_id_hash_prefix": _optional_text(
                    getattr(row, "claimed_by_hash_prefix", None),
                    field_name="claimed_by_hash_prefix",
                    max_length=16,
                ),
                "claim_token_hash_prefix": _optional_text(
                    getattr(row, "claim_token_hash_prefix", None),
                    field_name="claim_token_hash_prefix",
                    max_length=16,
                ),
                "claimed_at": getattr(row, "claimed_at", None).isoformat()
                if getattr(row, "claimed_at", None) is not None
                else None,
                "lease_expires_at": getattr(row, "lease_expires_at", None).isoformat()
                if getattr(row, "lease_expires_at", None) is not None
                else None,
            }
            max_attempts = max(1, _int_profile_value(getattr(row, "max_attempts", 1)))
            if claim_attempt_count >= max_attempts:
                row.status = "failed"
                row.next_attempt_at = None
                row.last_error_kind = "claim_lease_expired"
                failed_count += 1
                reclaim_result = "failed_max_claim_attempts"
            else:
                row.status = "pending"
                row.next_attempt_at = reclaim_now + timedelta(seconds=retry_delay_seconds)
                reclaimed_count += 1
                reclaim_result = "reclaimed_to_pending"
            row.claimed_by = None
            row.claimed_by_hash_prefix = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.claimed_at = None
            row.lease_expires_at = None
            delivery_json["last_expired_claim_reclaim"] = {
                "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_RECLAIM_PROFILE,
                "reclaim_result": reclaim_result,
                "reclaimed_at": reclaim_now.isoformat(),
                "retry_delay_seconds": retry_delay_seconds if reclaim_result == "reclaimed_to_pending" else None,
                "claim_attempt_count": claim_attempt_count,
                "max_attempts": max_attempts,
                "previous_claim": previous_claim,
                "raw_claim_token_returned": False,
                "raw_webhook_url_recorded": False,
                "notification_delivery_performed": False,
            }
            row.delivery_json = delivery_json
            reclaimed_rows.append(row)
        if rows:
            db.flush()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_RECLAIM_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "limit": bounded_limit,
            "reclaimed_count": reclaimed_count,
            "failed_count": failed_count,
            "processed_count": len(rows),
            "retry_delay_seconds": retry_delay_seconds,
            "notifications": [_serialize_payload_quality_alert_notification(row) for row in reclaimed_rows],
            "execution_policy": {
                "expired_claim_reclaim": True,
                "raw_claim_token_returned": False,
                "raw_claim_token_persisted": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "notification_delivery_performed": False,
                "payload_bytes_read": False,
            },
            "limitations": [
                "payload_quality_alert_notification_expired_claim_reclaim",
                "bounded_expired_claim_reclaim",
                "claim_token_hash_only_cleared",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "raw_webhook_urls_not_returned",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_payload_quality_alert_notification_delivery_result(
        self,
        db: Session,
        *,
        notification_id: int,
        delivery_result: str,
        http_status: int | None = None,
        error_kind: str | None = None,
        retry_delay_seconds: int = 300,
        worker_id: str | None = None,
        claim_token: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        delivery_now = now or datetime.now(UTC)
        notification_id_value = _required_positive_int(notification_id, field_name="notification_id")
        result_value = _normalize_choice(
            delivery_result,
            field_name="delivery_result",
            allowed={"sent", "retry_scheduled", "failed"},
        )
        if http_status is not None and (isinstance(http_status, bool) or not 100 <= http_status <= 599):
            raise ValueError("http_status must be between 100 and 599")
        error_kind_value = _optional_text(error_kind, field_name="error_kind", max_length=120)
        if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        if _is_sqlalchemy_session(db):
            raise ValueError("generated site crawler payload quality alert notification queue table has been removed")
        row = (
            db.query(GeneratedSiteCrawlerPayloadQualityAlertNotification)
            .filter(GeneratedSiteCrawlerPayloadQualityAlertNotification.id == notification_id_value)
            .one_or_none()
        )
        if row is None:
            raise ValueError("notification not found")
        if getattr(row, "claim_token_hash", None):
            normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
            normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
            expected_worker_hash = _optional_text(
                getattr(row, "claimed_by_hash_prefix", None),
                field_name="claimed_by_hash_prefix",
                max_length=16,
            )
            if expected_worker_hash != _stable_hash_prefix(normalized_worker_id):
                raise ValueError("worker_id does not match claimed notification")
            if getattr(row, "lease_expires_at", None) is None or getattr(row, "lease_expires_at") <= delivery_now:
                raise ValueError("notification claim lease expired")
            submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
            if not secrets.compare_digest(submitted_claim_token_hash, str(getattr(row, "claim_token_hash", ""))):
                raise ValueError("claim_token does not match claimed notification")
        row.attempt_count = _int_profile_value(getattr(row, "attempt_count", 0)) + 1
        row.last_attempt_at = delivery_now
        row.last_http_status = http_status
        row.last_error_kind = error_kind_value
        row.claimed_by = None
        row.claimed_by_hash_prefix = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claimed_at = None
        row.lease_expires_at = None
        if result_value == "sent":
            row.status = "sent"
            row.delivered_at = delivery_now
            row.next_attempt_at = None
        elif result_value == "failed":
            row.status = "failed"
            row.next_attempt_at = None
        else:
            row.status = "pending"
            row.next_attempt_at = delivery_now + timedelta(seconds=retry_delay_seconds)
        delivery_json = getattr(row, "delivery_json", None) if isinstance(getattr(row, "delivery_json", None), dict) else {}
        delivery_json["last_delivery_result"] = {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_DELIVERY_RECORD_PROFILE,
            "delivery_result": result_value,
            "http_status": http_status,
            "error_kind": error_kind_value,
            "recorded_at": delivery_now.isoformat(),
            "retry_delay_seconds": retry_delay_seconds if result_value == "retry_scheduled" else None,
            "notification_delivery_performed_by_endpoint": False,
            "raw_webhook_url_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_DELIVERY_RECORD_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "record_result": "recorded",
            "delivery_result": result_value,
            "notification": _serialize_payload_quality_alert_notification(row),
            "execution_policy": {
                "delivery_result_record": True,
                "notification_delivery_performed_by_endpoint": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_recorded": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "payload_quality_alert_notification_delivery_record",
                "external_delivery_result_record_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "raw_webhook_urls_not_returned",
                "payload_storage_key_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def payload_quality_alert_notification_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        retry_delay_seconds: int = 300,
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        tick_now = now or datetime.now(UTC)
        if dry_run is not True:
            raise ValueError("payload quality notification worker only supports dry_run=True")
        claim = self.claim_next_payload_quality_alert_notification(
            db,
            worker_id=worker_id,
            target_key=target_key,
            visibility_timeout_seconds=visibility_timeout_seconds,
            now=tick_now,
        )
        claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
        if claim_next_result != "claimed":
            return {
                "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_WORKER_TICK_PROFILE,
                "source": "generated_site_crawler_payload_quality_alert_notifications",
                "worker_tick_result": claim_next_result,
                "delivery_result": "idle",
                "dry_run": dry_run,
                "target_key": _optional_text(target_key, field_name="target_key", max_length=96),
                "notification_claim": claim,
                "delivery_record": None,
                "execution_policy": {
                    "claim_next": True,
                    "records_delivery_result": False,
                    "notification_delivery_performed": False,
                    "dry_run_default": True,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "raw_claim_token_persisted": False,
                },
                "limitations": [
                    "payload_quality_alert_notification_worker_tick",
                    "single_notification_per_tick",
                    "dry_run_delivery_placeholder_only",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_on_call_rotation",
                    "not_auto_repair_controller",
                    "raw_webhook_urls_not_returned",
                ],
            }
        notification = claim.get("notification") if isinstance(claim, dict) else None
        notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
        claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
        if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
            raise ValueError("claim response missing notification_id or claim_token")
        public_claim = dict(claim)
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        public_claim_policy = (
            dict(public_claim.get("execution_policy"))
            if isinstance(public_claim.get("execution_policy"), dict)
            else {}
        )
        public_claim_policy["raw_claim_token_returned_once"] = False
        public_claim_policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = public_claim_policy
        delivery_record = self.record_payload_quality_alert_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result="retry_scheduled",
            error_kind="dry_run_notification_delivery_not_sent",
            retry_delay_seconds=retry_delay_seconds,
            worker_id=worker_id,
            claim_token=claim_token,
            now=tick_now,
        )
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_WORKER_TICK_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_notifications",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "dry_run": dry_run,
            "target_key": _optional_text(target_key, field_name="target_key", max_length=96),
            "retry_delay_seconds": retry_delay_seconds,
            "notification_claim": public_claim,
            "delivery_record": delivery_record,
            "execution_policy": {
                "claim_next": True,
                "records_delivery_result": True,
                "notification_delivery_performed": False,
                "dry_run_default": True,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "raw_claim_token_persisted": False,
                "raw_claim_token_returned": False,
            },
            "limitations": [
                "payload_quality_alert_notification_worker_tick",
                "single_notification_per_tick",
                "dry_run_delivery_placeholder_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_repair_controller",
                "raw_webhook_urls_not_returned",
            ],
        }

    def payload_selector_drift_repair_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
        field_missing_rate_threshold: float = 0.5,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        crawler_filter = _optional_positive_int(site_crawler_id, field_name="site_crawler_id")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        minimum_payload_count = _required_positive_int(min_payload_count, field_name="min_payload_count")
        missing_rate_threshold = _ratio(field_missing_rate_threshold, field_name="field_missing_rate_threshold")
        crawler = None
        if crawler_filter is not None:
            crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_filter).one_or_none()

        query = db.query(GeneratedSiteCrawlerPayload)
        if crawler_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_filter)
        if run_filter is not None:
            query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        rows = (
            query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        payload_rows = rows[:bounded_limit]

        expected_fields = _frontier_payload_schema_fields(
            getattr(crawler, "field_schema_json", None) if crawler is not None else None
        )
        field_profiles = _selector_drift_field_profiles(
            payload_rows,
            expected_fields=expected_fields,
            missing_rate_threshold=missing_rate_threshold,
        )
        quality_trend = _selector_drift_quality_summary(
            payload_rows,
            crawler=crawler,
        )
        repair_candidates = [
            _selector_drift_repair_candidate(field)
            for field in field_profiles
            if field.get("repair_candidate") is True
        ][:20]
        findings = _selector_drift_findings(
            quality_trend=quality_trend,
            field_profiles=field_profiles,
            crawler_missing=crawler_filter is not None and crawler is None,
            expected_field_count=len(expected_fields),
        )
        if len(payload_rows) < minimum_payload_count:
            drift_status = "insufficient_payload_evidence"
        elif not expected_fields:
            drift_status = "missing_field_schema"
        elif any(candidate.get("severity") == "critical" for candidate in repair_candidates):
            drift_status = "selector_repair_review_critical"
        elif repair_candidates or findings:
            drift_status = "selector_repair_review_recommended"
        else:
            drift_status = "selector_drift_not_observed"

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_SELECTOR_DRIFT_REPAIR_PROFILE,
            "source": "generated_site_crawlers_and_generated_site_crawler_payloads_minimized_field_evidence",
            "limit": bounded_limit,
            "site_crawler_id_filter": crawler_filter,
            "generated_run_id_filter": run_filter,
            "site_crawler_found": crawler is not None if crawler_filter is not None else None,
            "sampled_payload_count": len(payload_rows),
            "payload_truncated": len(rows) > bounded_limit,
            "drift_status": drift_status,
            "findings": findings,
            "expected_schema_version": _expected_schema_version(crawler),
            "expected_selector_version": _expected_selector_version(crawler),
            "expected_field_count": len(expected_fields),
            "field_missing_rate_threshold": missing_rate_threshold,
            "quality_summary": quality_trend,
            "field_profiles": field_profiles,
            "repair_candidate_count": len(repair_candidates),
            "repair_candidates": repair_candidates,
            "profile_policy": {
                "read_model": "bounded_recent_payload_ledger_minimized_field_evidence",
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "returns_raw_field_value": False,
                "writes_repair_request": False,
                "updates_selectors": False,
                "auto_rolls_back_crawler": False,
            },
            "limitations": [
                "read_only_selector_drift_repair_profile",
                "bounded_recent_payload_rows_only",
                "minimized_field_evidence_only",
                "not_payload_body_reader",
                "payload_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "not_selector_repair_controller",
                "not_auto_repair_controller",
                "not_schema_migration",
                "not_crawler_execution",
            ],
        }

    def selector_repair_policy_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        site_crawler_id: int | None = None,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
        field_missing_rate_threshold: float = 0.5,
    ) -> dict[str, object]:
        drift = self.payload_selector_drift_repair_profile(
            db,
            limit=limit,
            site_crawler_id=site_crawler_id,
            generated_run_id=generated_run_id,
            min_payload_count=min_payload_count,
            field_missing_rate_threshold=field_missing_rate_threshold,
        )
        drift_status = str(drift.get("drift_status") or "unknown")
        current_decision = _selector_repair_policy_decision(drift_status)
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_REPAIR_POLICY_PROFILE,
            "source": "payload_selector_drift_repair_profile",
            "limit": drift.get("limit"),
            "site_crawler_id_filter": drift.get("site_crawler_id_filter"),
            "generated_run_id_filter": drift.get("generated_run_id_filter"),
            "sampled_payload_count": drift.get("sampled_payload_count"),
            "payload_truncated": drift.get("payload_truncated"),
            "drift_status": drift_status,
            "current_policy_decision": current_decision,
            "repair_candidate_count": drift.get("repair_candidate_count"),
            "expected_field_count": drift.get("expected_field_count"),
            "field_missing_rate_threshold": drift.get("field_missing_rate_threshold"),
            "permission_matrix": _selector_repair_permission_matrix(),
            "automation_boundaries": {
                "automatic_selector_mutation_allowed": False,
                "automatic_repair_request_enqueue_allowed": False,
                "candidate_trial_required_before_selector_update": True,
                "human_approval_required_before_selector_update_proposal": True,
                "patch_artifact_verification_required_before_apply": True,
                "post_apply_trial_required_before_promotion": True,
                "holdout_required_before_auto_promotion": True,
                "explicit_apply_required_for_controller_writes": True,
                "rollback_requires_explicit_controller_apply": True,
            },
            "current_drift_summary": {
                "findings": drift.get("findings"),
                "quality_summary": drift.get("quality_summary"),
                "repair_candidates": drift.get("repair_candidates"),
            },
            "profile_policy": {
                "read_model": "bounded_recent_payload_ledger_minimized_field_evidence",
                "writes_repair_request": False,
                "writes_trial_rows": False,
                "writes_selector_update": False,
                "writes_patch_artifact": False,
                "reads_payload_body": False,
                "returns_payload_storage_key": False,
                "returns_raw_selector": False,
                "returns_raw_field_value": False,
            },
            "limitations": [
                "read_only_selector_repair_policy_profile",
                "permission_boundary_only",
                "derived_from_selector_drift_repair_profile",
                "bounded_recent_payload_rows_only",
                "minimized_field_evidence_only",
                "not_selector_repair_controller",
                "not_auto_selector_mutation",
                "not_llm_selector_generator",
                "not_policy_enforcement_middleware",
                "payload_storage_key_not_returned",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def enqueue_selector_drift_repair_requests(
        self,
        db: Session,
        *,
        site_crawler_id: int,
        limit: int = 20,
        generated_run_id: int | None = None,
        min_payload_count: int = 3,
        field_missing_rate_threshold: float = 0.5,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(site_crawler_id, field_name="site_crawler_id")
        bounded_limit = _bounded_limit(limit)
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        requested_at = now or datetime.now(UTC)
        crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == normalized_crawler_id).one_or_none()
        if crawler is None:
            raise LookupError("generated site crawler not found")
        script_id = _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id")
        latest_run_id = _optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id")
        profile = self.payload_selector_drift_repair_profile(
            db,
            limit=bounded_limit,
            site_crawler_id=normalized_crawler_id,
            generated_run_id=run_filter,
            min_payload_count=min_payload_count,
            field_missing_rate_threshold=field_missing_rate_threshold,
        )
        repair_candidates = [
            candidate for candidate in profile.get("repair_candidates", []) if isinstance(candidate, dict)
        ][:bounded_limit]
        inserted_request_count = 0
        already_recorded_request_count = 0
        request_status_counts: dict[str, int] = {}
        request_profiles: list[dict[str, object]] = []
        for candidate in repair_candidates:
            run_key = _site_crawler_selector_drift_repair_run_key(
                crawler_id=normalized_crawler_id,
                generated_run_id=run_filter or latest_run_id,
                expected_schema_version=profile.get("expected_schema_version"),
                expected_selector_version=profile.get("expected_selector_version"),
                field_name_hash_prefix=candidate.get("field_name_hash_prefix"),
                selector_hash_prefix=candidate.get("selector_hash_prefix"),
            )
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
                    latest_run_id=run_filter or latest_run_id,
                    automation_kind="repair",
                    automation_status="selector_drift_repair_candidate",
                    deployment_status=_optional_text(
                        getattr(crawler, "deployment_status", None),
                        field_name="deployment_status",
                        max_length=64,
                    )
                    or "unknown",
                    trigger="generated_site_crawler_payload_selector_drift",
                    request_status="pending",
                    requested_at=requested_at,
                    request_json=_site_crawler_selector_drift_repair_request_json(
                        crawler=crawler,
                        profile=profile,
                        candidate=candidate,
                        run_key=run_key,
                        requested_at=requested_at,
                    ),
                )
                db.add(row)
                flush = getattr(db, "flush", None)
                if callable(flush):
                    flush()
            _increment_count(request_status_counts, request_status)
            request_profiles.append(
                _serialize_selector_drift_repair_request(
                    row,
                    request_status=request_status,
                    candidate=candidate,
                )
            )
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_REPAIR_REQUEST_ENQUEUE_PROFILE,
            "source": "generated_site_crawler_payload_selector_drift_repair_profile",
            "site_crawler_id": normalized_crawler_id,
            "limit": bounded_limit,
            "generated_run_id_filter": run_filter,
            "sampled_payload_count": profile.get("sampled_payload_count"),
            "drift_status": profile.get("drift_status"),
            "repair_candidate_count": len(repair_candidates),
            "inserted_request_count": inserted_request_count,
            "already_recorded_request_count": already_recorded_request_count,
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "requests": request_profiles,
            "enqueue_policy": {
                "automation_kind": "repair",
                "automation_status": "selector_drift_repair_candidate",
                "run_key_scope": "site_crawler_id_generated_run_schema_selector_field_hash",
                "writes_repair_request": True,
                "updates_selectors": False,
                "launches_repair": False,
                "auto_promotes_script": False,
                "raw_selectors_returned": False,
                "raw_field_values_returned": False,
            },
            "limitations": [
                "selector_drift_repair_request_enqueue_only",
                "derived_from_bounded_selector_drift_repair_profile",
                "request_ledger_only",
                "not_selector_repair_executor",
                "not_llm_call",
                "not_crawler_execution",
                "not_auto_script_promotion",
                "not_selector_update",
                "not_rollback_controller",
                "payload_storage_key_not_returned",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def process_claimed_selector_drift_repair_request(
        self,
        db: Session,
        *,
        request_id: int,
        worker_id: str,
        claim_token: str,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(request_id, field_name="request_id")
        normalized_worker_id = _required_worker_id(worker_id)
        normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
        processed_at = now or datetime.now(UTC)
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == normalized_request_id)
            .one_or_none()
        )
        if row is None:
            return _selector_drift_repair_process_response(
                row=None,
                process_result="not_found",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
            )
        claim_token_hash_prefix = _optional_text(
            getattr(row, "claim_token_hash_prefix", None),
            field_name="claim_token_hash_prefix",
            max_length=16,
        )
        if getattr(row, "request_status", None) != "claimed":
            return _selector_drift_repair_process_response(
                row=row,
                process_result="not_claimed",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if getattr(row, "automation_kind", None) != "repair" or getattr(row, "automation_status", None) != "selector_drift_repair_candidate":
            return _selector_drift_repair_process_response(
                row=row,
                process_result="not_selector_drift_repair_request",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        if getattr(row, "claimed_by_worker", None) != normalized_worker_id:
            return _selector_drift_repair_process_response(
                row=row,
                process_result="worker_mismatch",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        lease_expires_at = getattr(row, "claim_expires_at", None)
        if not isinstance(lease_expires_at, datetime) or _normalize_datetime(lease_expires_at) <= _normalize_datetime(processed_at):
            return _selector_drift_repair_process_response(
                row=row,
                process_result="lease_expired",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        expected_claim_token_hash = _optional_text(
            getattr(row, "claim_token_hash", None),
            field_name="claim_token_hash",
            max_length=64,
        )
        submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
        if expected_claim_token_hash is None or not secrets.compare_digest(
            submitted_claim_token_hash,
            expected_claim_token_hash,
        ):
            return _selector_drift_repair_process_response(
                row=row,
                process_result="claim_token_mismatch",
                worker_id=normalized_worker_id,
                processed_at=processed_at,
                repair_plan=None,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        repair_plan = _selector_drift_repair_plan_from_request(row)
        row.request_status = "completed"
        row.completed_at = processed_at
        row.completion_status = "completed"
        row.completion_json = {
            "profile": "generated-site-crawler-selector-drift-repair-request-completion-v1",
            "worker_id": normalized_worker_id,
            "completed_at": processed_at.isoformat(),
            "completion_status": "completed",
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": getattr(row, "claim_count", None),
            "repair_plan": repair_plan,
            "execution_policy": {
                "plan_only": True,
                "llm_called": False,
                "updates_selectors": False,
                "auto_promotes_script": False,
                "raw_selectors_returned": False,
                "raw_field_values_returned": False,
            },
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _selector_drift_repair_process_response(
            row=row,
            process_result="completed_plan_only",
            worker_id=normalized_worker_id,
            processed_at=processed_at,
            repair_plan=repair_plan,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    def selector_drift_repair_trial_profile(
        self,
        db: Session,
        *,
        request_id: int,
        limit: int = 20,
        min_selector_success_rate: float = 0.8,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(request_id, field_name="request_id")
        bounded_limit = _bounded_limit(limit)
        success_threshold = _ratio(min_selector_success_rate, field_name="min_selector_success_rate")
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == normalized_request_id)
            .one_or_none()
        )
        requested_json = getattr(row, "request_json", None) if row is not None else None
        request_json = requested_json if isinstance(requested_json, dict) else {}
        crawler_profile = request_json.get("crawler") if isinstance(request_json.get("crawler"), dict) else {}
        candidate = request_json.get("repair_candidate") if isinstance(request_json.get("repair_candidate"), dict) else {}
        crawler_id = _optional_positive_int(crawler_profile.get("id"), field_name="site_crawler_id")
        candidate_field_hash = _plain_hash_prefix(str(candidate.get("field_name_hash_prefix")))
        crawler = (
            db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id).one_or_none()
            if crawler_id is not None
            else None
        )
        expected_fields = _frontier_payload_schema_fields(
            getattr(crawler, "field_schema_json", None) if crawler is not None else None
        )
        target_field = _selector_drift_expected_field_by_hash(
            expected_fields,
            field_name_hash_prefix=candidate_field_hash,
        )

        payload_rows: list[GeneratedSiteCrawlerPayload] = []
        if crawler_id is not None:
            query = (
                db.query(GeneratedSiteCrawlerPayload)
                .filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_id)
                .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
            )
            latest_run_id = _optional_positive_int(getattr(row, "latest_run_id", None), field_name="latest_run_id")
            if latest_run_id is not None:
                query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == latest_run_id)
            payload_rows = (
                query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        sampled_payloads = payload_rows[:bounded_limit]
        sample_truncated = len(payload_rows) > bounded_limit
        trial_evidence = _selector_drift_repair_trial_evidence(
            sampled_payloads,
            field_name_hash_prefix=candidate_field_hash,
        )
        success_rate = trial_evidence["selector_success_rate"]

        if row is None:
            trial_status = "not_found"
            recommended_action = "inspect_repair_request_id"
        elif getattr(row, "automation_kind", None) != "repair" or getattr(row, "automation_status", None) != "selector_drift_repair_candidate":
            trial_status = "not_selector_drift_repair_request"
            recommended_action = "use_selector_drift_repair_request"
        elif crawler_id is None:
            trial_status = "blocked_missing_crawler_reference"
            recommended_action = "recreate_repair_request_from_selector_drift_profile"
        elif crawler is None:
            trial_status = "blocked_crawler_not_found"
            recommended_action = "inspect_site_crawler_registry"
        elif not expected_fields:
            trial_status = "blocked_missing_field_schema"
            recommended_action = "add_site_crawler_field_schema_before_selector_trial"
        elif target_field is None:
            trial_status = "blocked_target_field_not_in_schema"
            recommended_action = "refresh_repair_request_from_current_field_schema"
        elif trial_evidence["observed_payload_count"] <= 0:
            trial_status = "insufficient_trial_evidence"
            recommended_action = "collect_more_schema_guided_payload_evidence"
        elif success_rate >= success_threshold:
            trial_status = "selector_trial_passed"
            recommended_action = "do_not_update_selector_without_additional_drift_evidence"
        else:
            trial_status = "selector_trial_failed"
            recommended_action = "run_generated_spec_selector_repair_trial_before_selector_update"

        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_REPAIR_TRIAL_PROFILE,
            "source": "generated_crawler_automation_requests_and_minimized_payload_field_evidence",
            "request_id": normalized_request_id,
            "site_crawler_id": crawler_id,
            "request_found": row is not None,
            "site_crawler_found": crawler is not None if crawler_id is not None else None,
            "limit": bounded_limit,
            "sampled_payload_count": len(sampled_payloads),
            "payload_truncated": sample_truncated,
            "trial_status": trial_status,
            "recommended_action": recommended_action,
            "min_selector_success_rate": success_threshold,
            "expected_schema_version": _expected_schema_version(crawler),
            "expected_selector_version": _expected_selector_version(crawler),
            "field_name": _low_cardinality_value(candidate.get("field_name"), fallback="unknown"),
            "field_name_hash_prefix": candidate_field_hash,
            "selector_hash_prefix": (
                _stable_hash_prefix(target_field.get("selector"))
                if isinstance(target_field, dict) and target_field.get("selector")
                else _plain_hash_prefix(str(candidate.get("selector_hash_prefix")))
            ),
            "candidate_selector_hash_prefix": _plain_hash_prefix(str(candidate.get("selector_hash_prefix"))),
            "field_in_current_schema": target_field is not None,
            "trial_evidence": trial_evidence,
            "execution_policy": {
                "read_model": "bounded_recent_payload_ledger_minimized_field_evidence",
                "payload_body_read": False,
                "dom_read": False,
                "selector_trial_evidence": "minimized_field_evidence_replay",
                "llm_called": False,
                "candidate_selector_generated": False,
                "updates_selectors": False,
                "auto_promotes_script": False,
                "raw_selectors_returned": False,
                "raw_field_values_returned": False,
                "request_json_returned": False,
            },
            "limitations": [
                "selector_drift_repair_trial_profile",
                "bounded_recent_payload_rows_only",
                "minimized_field_evidence_only",
                "payload_body_not_read",
                "dom_not_read",
                "not_candidate_selector_generator",
                "not_llm_call",
                "not_selector_update",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "request_json_not_returned",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def selector_drift_candidate_selector_trial_profile(
        self,
        db: Session,
        *,
        request_id: int,
        limit: int = 20,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_candidate_selectors: int = 8,
        min_candidate_success_rate: float = 0.8,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(request_id, field_name="request_id")
        bounded_limit = _bounded_limit(limit)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        selector_limit = _bounded_selector_candidate_limit(max_candidate_selectors)
        success_threshold = _ratio(min_candidate_success_rate, field_name="min_candidate_success_rate")
        row = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == normalized_request_id)
            .one_or_none()
        )
        requested_json = getattr(row, "request_json", None) if row is not None else None
        request_json = requested_json if isinstance(requested_json, dict) else {}
        crawler_profile = request_json.get("crawler") if isinstance(request_json.get("crawler"), dict) else {}
        candidate = request_json.get("repair_candidate") if isinstance(request_json.get("repair_candidate"), dict) else {}
        crawler_id = _optional_positive_int(crawler_profile.get("id"), field_name="site_crawler_id")
        candidate_field_hash = _plain_hash_prefix(str(candidate.get("field_name_hash_prefix")))
        crawler = (
            db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id).one_or_none()
            if crawler_id is not None
            else None
        )
        expected_fields = _frontier_payload_schema_fields(
            getattr(crawler, "field_schema_json", None) if crawler is not None else None
        )
        target_field = _selector_drift_expected_field_by_hash(
            expected_fields,
            field_name_hash_prefix=candidate_field_hash,
        )
        target_field_name = target_field.get("name") if isinstance(target_field, dict) else candidate.get("field_name")
        selector_candidates = _selector_drift_candidate_selectors(
            field_name=str(target_field_name or ""),
            current_selector=target_field.get("selector") if isinstance(target_field, dict) else None,
            limit=selector_limit,
        )
        payload_rows: list[GeneratedSiteCrawlerPayload] = []
        if crawler_id is not None:
            query = (
                db.query(GeneratedSiteCrawlerPayload)
                .filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_id)
                .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
            )
            latest_run_id = _optional_positive_int(getattr(row, "latest_run_id", None), field_name="latest_run_id")
            if latest_run_id is not None:
                query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == latest_run_id)
            payload_rows = (
                query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        sampled_payloads = payload_rows[:bounded_limit]
        sample_truncated = len(payload_rows) > bounded_limit
        trial_evidence = _selector_drift_candidate_selector_trial_evidence(
            db,
            sampled_payloads,
            selector_candidates=selector_candidates,
            source_byte_limit=source_byte_limit,
        )
        candidate_profiles = trial_evidence["candidate_profiles"]
        best_candidate = candidate_profiles[0] if candidate_profiles else None
        best_success_rate = (
            best_candidate.get("candidate_success_rate")
            if isinstance(best_candidate, dict)
            else None
        )

        if row is None:
            trial_status = "not_found"
            recommended_action = "inspect_repair_request_id"
        elif getattr(row, "automation_kind", None) != "repair" or getattr(row, "automation_status", None) != "selector_drift_repair_candidate":
            trial_status = "not_selector_drift_repair_request"
            recommended_action = "use_selector_drift_repair_request"
        elif crawler_id is None:
            trial_status = "blocked_missing_crawler_reference"
            recommended_action = "recreate_repair_request_from_selector_drift_profile"
        elif crawler is None:
            trial_status = "blocked_crawler_not_found"
            recommended_action = "inspect_site_crawler_registry"
        elif target_field is None:
            trial_status = "blocked_target_field_not_in_schema"
            recommended_action = "refresh_repair_request_from_current_field_schema"
        elif not selector_candidates:
            trial_status = "blocked_no_candidate_selectors"
            recommended_action = "run_generated_spec_selector_repair_trial"
        elif trial_evidence["source_artifact_read_count"] <= 0:
            trial_status = "insufficient_source_artifact_evidence"
            recommended_action = "collect_or_repair_source_capture_artifacts"
        elif isinstance(best_success_rate, float) and best_success_rate >= success_threshold:
            trial_status = "candidate_selector_trial_passed"
            recommended_action = "review_candidate_selector_before_schema_update"
        else:
            trial_status = "candidate_selector_trial_failed"
            recommended_action = "run_llm_or_generated_spec_selector_repair_trial"

        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_PROFILE,
            "source": "generated_crawler_automation_requests_source_capture_artifacts",
            "request_id": normalized_request_id,
            "site_crawler_id": crawler_id,
            "script_id": getattr(row, "script_id", None) if row is not None else None,
            "generated_run_id": getattr(row, "latest_run_id", None) if row is not None else None,
            "request_found": row is not None,
            "site_crawler_found": crawler is not None if crawler_id is not None else None,
            "limit": bounded_limit,
            "sampled_payload_count": len(sampled_payloads),
            "payload_truncated": sample_truncated,
            "max_source_bytes": source_byte_limit,
            "max_candidate_selectors": selector_limit,
            "trial_status": trial_status,
            "recommended_action": recommended_action,
            "min_candidate_success_rate": success_threshold,
            "expected_schema_version": _expected_schema_version(crawler),
            "expected_selector_version": _expected_selector_version(crawler),
            "field_name": _low_cardinality_value(candidate.get("field_name"), fallback="unknown"),
            "field_name_hash_prefix": candidate_field_hash,
            "field_in_current_schema": target_field is not None,
            "candidate_selector_count": len(selector_candidates),
            "candidate_profiles": candidate_profiles,
            "best_candidate_profile": best_candidate,
            "trial_evidence": {
                key: value
                for key, value in trial_evidence.items()
                if key != "candidate_profiles"
            },
            "execution_policy": {
                "read_model": "bounded_recent_payload_source_capture_artifacts",
                "source_capture_bytes_read": True,
                "payload_body_read": False,
                "dom_read": True,
                "candidate_selector_source": "deterministic_schema_field_selector_candidates",
                "llm_called": False,
                "updates_selectors": False,
                "auto_promotes_script": False,
                "raw_selectors_returned": False,
                "raw_field_values_returned": False,
                "raw_dom_returned": False,
                "raw_urls_returned": False,
                "request_json_returned": False,
            },
            "limitations": [
                "selector_drift_candidate_selector_trial_profile",
                "bounded_recent_payload_rows_only",
                "bounded_source_capture_artifact_reads",
                "deterministic_candidate_selectors_only",
                "not_llm_call",
                "not_generated_spec_repair_execution",
                "not_selector_update",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "request_json_not_returned",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def record_selector_drift_candidate_selector_trials(
        self,
        db: Session,
        *,
        request_id: int,
        limit: int = 20,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_candidate_selectors: int = 8,
        min_candidate_success_rate: float = 0.8,
    ) -> dict[str, object]:
        trial_profile = self.selector_drift_candidate_selector_trial_profile(
            db,
            request_id=request_id,
            limit=limit,
            max_source_bytes=max_source_bytes,
            max_candidate_selectors=max_candidate_selectors,
            min_candidate_success_rate=min_candidate_success_rate,
        )
        row = _selector_repair_trial_row_from_profile(trial_profile)
        recorded_count = 0
        already_recorded_count = 0
        skipped_count = 0
        ledger_profiles: list[dict[str, object]] = []
        status_counts: dict[str, int] = {}
        if row is None:
            skipped_count = 1
        elif _is_sqlalchemy_session(db):
            skipped_count = 1
            _increment_count(status_counts, row.trial_status)
        else:
            existing = (
                db.query(GeneratedSiteCrawlerSelectorRepairTrial)
                .filter(GeneratedSiteCrawlerSelectorRepairTrial.trial_key == row.trial_key)
                .one_or_none()
            )
            if existing is not None:
                already_recorded_count = 1
                ledger_profiles.append(_serialize_selector_repair_trial_ledger_row(existing))
                _increment_count(status_counts, getattr(existing, "trial_status", "unknown"))
            else:
                db.add(row)
                recorded_count = 1
                ledger_profiles.append(_serialize_selector_repair_trial_ledger_row(row))
                _increment_count(status_counts, row.trial_status)
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_LEDGER_PROFILE,
            "source": "generated_site_crawler_selector_repair_trials",
            "request_id": trial_profile["request_id"],
            "site_crawler_id": trial_profile.get("site_crawler_id"),
            "source_profile": trial_profile["profile"],
            "trial_status": trial_profile["trial_status"],
            "recorded_trial_count": recorded_count,
            "already_recorded_trial_count": already_recorded_count,
            "skipped_trial_count": skipped_count,
            "trial_status_counts": dict(sorted(status_counts.items())),
            "ledger_profiles": ledger_profiles,
            **(
                {
                    "ledger_status": "not_persisted_removed_ledger",
                    "ledger_table": None,
                    "removed_table": "generated_site_crawler_selector_repair_trials",
                    "removed_ledger_table_query": False,
                }
                if row is not None and _is_sqlalchemy_session(db)
                else {}
            ),
            "ledger_policy": {
                "candidate_selector_trial_evidence_only": True,
                "selector_update": False,
                "auto_promotes_script": False,
                "llm_called": False,
                "returns_raw_selector": False,
                "returns_raw_dom": False,
                "returns_raw_field_value": False,
                "returns_raw_url": False,
            },
            "limitations": [
                "bounded_selector_repair_trial_ledger_write",
                "candidate_selector_trial_evidence_only",
                *(
                    [
                        "generated_site_crawler_selector_repair_trial_ledger_removed",
                        "selector_repair_trial_not_persisted",
                    ]
                    if row is not None and _is_sqlalchemy_session(db)
                    else []
                ),
                "not_selector_update",
                "not_auto_script_promotion",
                "not_llm_call",
                "not_generated_spec_repair_execution",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def approve_selector_drift_candidate_selector_trial(
        self,
        db: Session,
        *,
        trial_id: int,
        decision: str,
        reviewer_id: str,
        review_note: str | None = None,
    ) -> dict[str, object]:
        normalized_trial_id = _required_positive_int(trial_id, field_name="trial_id")
        normalized_decision = _normalize_choice(
            decision,
            field_name="decision",
            allowed={"approve", "reject", "needs_llm_repair"},
        )
        normalized_reviewer = _required_text(reviewer_id, field_name="reviewer_id", max_length=255)
        normalized_note = _optional_text(review_note, field_name="review_note", max_length=1000)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_APPROVAL_PROFILE,
                "source": "removed_generated_site_crawler_selector_repair_trial_and_approval_ledgers",
                "trial_id": normalized_trial_id,
                "request_id": None,
                "site_crawler_id": None,
                "decision": normalized_decision,
                "reviewer_id_hash_prefix": _plain_hash_prefix(normalized_reviewer),
                "review_note_recorded": normalized_note is not None,
                "approval_status": "not_persisted_removed_ledger",
                "recorded_approval_count": 0,
                "already_recorded_approval_count": 0,
                "selector_update_proposal_allowed": False,
                "approval_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_repair_approvals",
                "removed_source_table": "generated_site_crawler_selector_repair_trials",
                "removed_ledger_table_query": False,
                "approval_policy": {
                    "requires_reviewer": True,
                    "requires_candidate_trial_passed": True,
                    "requires_selector_hash": True,
                    "selector_update": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "raw_selector_returned": False,
                    "raw_dom_returned": False,
                    "raw_field_value_returned": False,
                    "raw_url_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_repair_trial_ledger_removed",
                    "generated_site_crawler_selector_repair_approval_ledger_removed",
                    "selector_repair_approval_not_persisted",
                    "not_selector_update",
                    "not_selector_update_proposal_executor",
                    "not_generated_spec_repair_execution",
                    "not_llm_call",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        trial = (
            db.query(GeneratedSiteCrawlerSelectorRepairTrial)
            .filter(GeneratedSiteCrawlerSelectorRepairTrial.id == normalized_trial_id)
            .one_or_none()
        )
        if trial is None:
            raise LookupError("selector repair trial not found")
        row = _selector_repair_approval_row_from_trial(
            trial,
            decision=normalized_decision,
            reviewer_id=normalized_reviewer,
            review_note=normalized_note,
        )
        existing = (
            db.query(GeneratedSiteCrawlerSelectorRepairApproval)
            .filter(GeneratedSiteCrawlerSelectorRepairApproval.approval_key == row.approval_key)
            .one_or_none()
        )
        recorded_count = 0
        already_recorded_count = 0
        if existing is not None:
            already_recorded_count = 1
            ledger_profile = _serialize_selector_repair_approval_row(existing)
            approval_status = getattr(existing, "approval_status", None)
        else:
            db.add(row)
            recorded_count = 1
            ledger_profile = _serialize_selector_repair_approval_row(row)
            approval_status = row.approval_status
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_CANDIDATE_SELECTOR_TRIAL_APPROVAL_PROFILE,
            "source": "generated_site_crawler_selector_repair_approvals",
            "trial_id": normalized_trial_id,
            "request_id": getattr(trial, "request_id", None),
            "site_crawler_id": getattr(trial, "site_crawler_id", None),
            "decision": normalized_decision,
            "approval_status": approval_status,
            "recorded_approval_count": recorded_count,
            "already_recorded_approval_count": already_recorded_count,
            "selector_update_proposal_allowed": approval_status == "approved_for_selector_update_proposal",
            "approval_profile": ledger_profile,
            "approval_policy": {
                "requires_reviewer": True,
                "requires_candidate_trial_passed": True,
                "requires_selector_hash": True,
                "selector_update": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
                "raw_selector_returned": False,
                "raw_dom_returned": False,
                "raw_field_value_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "selector_repair_approval_ledger_only",
                "not_selector_update",
                "not_selector_update_proposal_executor",
                "not_generated_spec_repair_execution",
                "not_llm_call",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_selector_drift_selector_update_proposal(
        self,
        db: Session,
        *,
        approval_id: int,
    ) -> dict[str, object]:
        normalized_approval_id = _required_positive_int(approval_id, field_name="approval_id")
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_UPDATE_PROPOSAL_PROFILE,
                "source": "removed_generated_site_crawler_selector_repair_approval_and_update_proposal_ledgers",
                "approval_id": normalized_approval_id,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "approval_status": "skipped_removed_ledger",
                "proposal_status": "not_persisted_removed_ledger",
                "recorded_proposal_count": 0,
                "already_recorded_proposal_count": 0,
                "proposal_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_update_proposals",
                "removed_source_table": "generated_site_crawler_selector_repair_approvals",
                "removed_ledger_table_query": False,
                "proposal_policy": {
                    "requires_approved_selector_repair_approval": True,
                    "selector_materialization_required": True,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "raw_selector_returned": False,
                    "raw_field_value_returned": False,
                    "raw_dom_returned": False,
                    "raw_url_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_repair_approval_ledger_removed",
                    "generated_site_crawler_selector_update_proposal_ledger_removed",
                    "selector_update_proposal_not_persisted",
                    "hash_only_selector_candidate",
                    "selector_materialization_required_before_update",
                    "not_selector_update",
                    "not_crawler_registry_update",
                    "not_generated_spec_repair_execution",
                    "not_llm_call",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        approval = (
            db.query(GeneratedSiteCrawlerSelectorRepairApproval)
            .filter(GeneratedSiteCrawlerSelectorRepairApproval.id == normalized_approval_id)
            .one_or_none()
        )
        if approval is None:
            raise LookupError("selector repair approval not found")
        row = _selector_update_proposal_row_from_approval(approval)
        existing = (
            db.query(GeneratedSiteCrawlerSelectorUpdateProposal)
            .filter(GeneratedSiteCrawlerSelectorUpdateProposal.proposal_key == row.proposal_key)
            .one_or_none()
        )
        recorded_count = 0
        already_recorded_count = 0
        if existing is not None:
            already_recorded_count = 1
            proposal_profile = _serialize_selector_update_proposal_row(existing)
            proposal_status = getattr(existing, "proposal_status", None)
        else:
            db.add(row)
            recorded_count = 1
            proposal_profile = _serialize_selector_update_proposal_row(row)
            proposal_status = row.proposal_status
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_UPDATE_PROPOSAL_PROFILE,
            "source": "generated_site_crawler_selector_update_proposals",
            "approval_id": normalized_approval_id,
            "trial_id": getattr(approval, "trial_id", None),
            "request_id": getattr(approval, "request_id", None),
            "site_crawler_id": getattr(approval, "site_crawler_id", None),
            "approval_status": getattr(approval, "approval_status", None),
            "proposal_status": proposal_status,
            "recorded_proposal_count": recorded_count,
            "already_recorded_proposal_count": already_recorded_count,
            "proposal_profile": proposal_profile,
            "proposal_policy": {
                "requires_approved_selector_repair_approval": True,
                "selector_materialization_required": True,
                "selector_update_written": False,
                "crawler_updated": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_dom_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "selector_update_proposal_ledger_only",
                "hash_only_selector_candidate",
                "selector_materialization_required_before_update",
                "not_selector_update",
                "not_crawler_registry_update",
                "not_generated_spec_repair_execution",
                "not_llm_call",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_selector_drift_selector_materialization_request(
        self,
        db: Session,
        *,
        proposal_id: int,
        materialization_kind: str = "generated_spec_selector_materialization",
    ) -> dict[str, object]:
        normalized_proposal_id = _required_positive_int(proposal_id, field_name="proposal_id")
        normalized_kind = _normalize_choice(
            materialization_kind,
            field_name="materialization_kind",
            allowed={"generated_spec_selector_materialization", "manual_selector_materialization"},
        )
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_REQUEST_PROFILE,
                "source": "removed_generated_site_crawler_selector_update_proposal_and_materialization_request_ledgers",
                "proposal_id": normalized_proposal_id,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "proposal_status": "skipped_removed_ledger",
                "materialization_kind": normalized_kind,
                "materialization_status": "not_persisted_removed_ledger",
                "recorded_materialization_request_count": 0,
                "already_recorded_materialization_request_count": 0,
                "materialization_request_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_materialization_requests",
                "removed_source_table": "generated_site_crawler_selector_update_proposals",
                "removed_ledger_table_query": False,
                "request_policy": {
                    "requires_pending_selector_materialization_proposal": True,
                    "work_queue_enqueue_only": False,
                    "selector_materialized": False,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "llm_called": False,
                    "raw_selector_returned": False,
                    "raw_field_value_returned": False,
                    "raw_dom_returned": False,
                    "raw_url_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_update_proposal_ledger_removed",
                    "generated_site_crawler_selector_materialization_request_ledger_removed",
                    "selector_materialization_request_not_persisted",
                    "not_selector_materializer",
                    "not_generated_spec_repair_execution",
                    "not_llm_call",
                    "not_selector_update",
                    "not_crawler_registry_update",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        proposal = (
            db.query(GeneratedSiteCrawlerSelectorUpdateProposal)
            .filter(GeneratedSiteCrawlerSelectorUpdateProposal.id == normalized_proposal_id)
            .one_or_none()
        )
        if proposal is None:
            raise LookupError("selector update proposal not found")
        row = _selector_materialization_request_row_from_proposal(proposal, materialization_kind=normalized_kind)
        existing = (
            db.query(GeneratedSiteCrawlerSelectorMaterializationRequest)
            .filter(GeneratedSiteCrawlerSelectorMaterializationRequest.request_key == row.request_key)
            .one_or_none()
        )
        recorded_count = 0
        already_recorded_count = 0
        if existing is not None:
            already_recorded_count = 1
            request_profile = _serialize_selector_materialization_request_row(existing)
            materialization_status = getattr(existing, "materialization_status", None)
        else:
            db.add(row)
            recorded_count = 1
            request_profile = _serialize_selector_materialization_request_row(row)
            materialization_status = row.materialization_status
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_REQUEST_PROFILE,
            "source": "generated_site_crawler_selector_materialization_requests",
            "proposal_id": normalized_proposal_id,
            "approval_id": getattr(proposal, "approval_id", None),
            "trial_id": getattr(proposal, "trial_id", None),
            "request_id": getattr(proposal, "request_id", None),
            "site_crawler_id": getattr(proposal, "site_crawler_id", None),
            "proposal_status": getattr(proposal, "proposal_status", None),
            "materialization_kind": normalized_kind,
            "materialization_status": materialization_status,
            "recorded_materialization_request_count": recorded_count,
            "already_recorded_materialization_request_count": already_recorded_count,
            "materialization_request_profile": request_profile,
            "request_policy": {
                "requires_pending_selector_materialization_proposal": True,
                "work_queue_enqueue_only": True,
                "selector_materialized": False,
                "selector_update_written": False,
                "crawler_updated": False,
                "llm_called": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_dom_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "selector_materialization_request_ledger_only",
                "not_selector_materializer",
                "not_generated_spec_repair_execution",
                "not_llm_call",
                "not_selector_update",
                "not_crawler_registry_update",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def process_selector_drift_selector_materialization_request(
        self,
        db: Session,
        *,
        materialization_request_id: int,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(
            materialization_request_id,
            field_name="materialization_request_id",
        )
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PLAN_PROFILE,
                "source": "removed_generated_site_crawler_selector_materialization_request_ledger",
                "materialization_request_id": normalized_request_id,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "previous_materialization_status": None,
                "materialization_status": "skipped_removed_ledger",
                "materialization_plan_recorded_count": 0,
                "materialization_plan_skipped_count": 1,
                "materialization_plan": None,
                "materialization_request_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_materialization_requests",
                "removed_ledger_table_query": False,
                "process_policy": {
                    "requires_pending_materialization_request": True,
                    "selector_patch_artifact_planned": False,
                    "selector_materialized": False,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "llm_called": False,
                    "raw_selector_returned": False,
                    "raw_field_value_returned": False,
                    "raw_dom_returned": False,
                    "raw_url_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_materialization_request_ledger_removed",
                    "selector_materialization_plan_skipped",
                    "not_raw_selector_patch_artifact",
                    "not_selector_materializer_runtime",
                    "not_generated_spec_repair_execution",
                    "not_llm_call",
                    "not_selector_update",
                    "not_crawler_registry_update",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorMaterializationRequest)
            .filter(GeneratedSiteCrawlerSelectorMaterializationRequest.id == normalized_request_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector materialization request not found")

        previous_status = getattr(row, "materialization_status", None)
        materialization_plan = _selector_materialization_plan_from_request(row)
        if previous_status == "pending":
            row.materialization_status = "materialization_plan_recorded"
            row.attempt_count = int(getattr(row, "attempt_count", 0) or 0) + 1
            request_json = getattr(row, "request_json", None)
            if not isinstance(request_json, dict):
                request_json = {}
            row.request_json = {
                **request_json,
                "materialization_status": row.materialization_status,
                "selector_materialization_plan": materialization_plan,
                "selector_materialized": False,
                "selector_update_written": False,
                "crawler_updated": False,
                "llm_called": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_dom_returned": False,
                "raw_url_returned": False,
            }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()

        request_profile = _serialize_selector_materialization_request_row(row)
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PLAN_PROFILE,
            "source": "generated_site_crawler_selector_materialization_requests",
            "materialization_request_id": normalized_request_id,
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "previous_materialization_status": previous_status,
            "materialization_status": getattr(row, "materialization_status", None),
            "materialization_plan_recorded_count": 1 if previous_status == "pending" else 0,
            "materialization_plan_skipped_count": 0 if previous_status == "pending" else 1,
            "materialization_plan": materialization_plan,
            "materialization_request_profile": request_profile,
            "process_policy": {
                "requires_pending_materialization_request": True,
                "selector_patch_artifact_planned": previous_status == "pending",
                "selector_materialized": False,
                "selector_update_written": False,
                "crawler_updated": False,
                "llm_called": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_dom_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "selector_materialization_plan_only",
                "selector_patch_artifact_metadata_only",
                "not_raw_selector_patch_artifact",
                "not_selector_materializer_runtime",
                "not_generated_spec_repair_execution",
                "not_llm_call",
                "not_selector_update",
                "not_crawler_registry_update",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def materialize_selector_drift_deterministic_patch_artifact(
        self,
        db: Session,
        *,
        materialization_request_id: int,
        limit: int = 20,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_candidate_selectors: int = 8,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(
            materialization_request_id,
            field_name="materialization_request_id",
        )
        bounded_limit = _bounded_limit(limit)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        selector_limit = _bounded_selector_candidate_limit(max_candidate_selectors)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PATCH_ARTIFACT_PROFILE,
                "source": "removed_generated_site_crawler_selector_materialization_request_and_patch_artifact_ledgers",
                "materialization_request_id": normalized_request_id,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "generated_run_id": None,
                "limit": bounded_limit,
                "payload_truncated": False,
                "materialization_status": "skipped_removed_ledger",
                "materialization": None,
                "recorded_patch_artifact_count": 0,
                "already_recorded_patch_artifact_count": 0,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_source_table": "generated_site_crawler_selector_materialization_requests",
                "removed_ledger_table_query": False,
                "materialization_policy": {
                    "requires_materialization_plan_recorded": True,
                    "requires_matching_deterministic_selector_hash": True,
                    "requires_source_artifact_evidence": True,
                    "patch_artifact_body_written": False,
                    "patch_storage_key_returned": False,
                    "patch_content_returned": False,
                    "raw_selector_returned": False,
                    "raw_field_value_returned": False,
                    "raw_dom_returned": False,
                    "raw_url_returned": False,
                    "llm_called": False,
                    "crawler_updated": False,
                    "auto_promotes_script": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_materialization_request_ledger_removed",
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_artifact_not_materialized",
                    "not_llm_call",
                    "not_generated_spec_provider_call",
                    "not_selector_update",
                    "not_auto_script_promotion",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        request = (
            db.query(GeneratedSiteCrawlerSelectorMaterializationRequest)
            .filter(GeneratedSiteCrawlerSelectorMaterializationRequest.id == normalized_request_id)
            .one_or_none()
        )
        if request is None:
            raise LookupError("selector materialization request not found")
        repair_request = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.id == getattr(request, "request_id", None))
            .one_or_none()
        )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(request, "site_crawler_id", None))
            .one_or_none()
        )
        payload_rows: list[GeneratedSiteCrawlerPayload] = []
        crawler_id = _optional_positive_int(getattr(request, "site_crawler_id", None), field_name="site_crawler_id")
        if crawler_id is not None:
            query = (
                db.query(GeneratedSiteCrawlerPayload)
                .filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_id)
                .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
            )
            run_id = _optional_positive_int(getattr(request, "generated_run_id", None), field_name="generated_run_id")
            if run_id is not None:
                query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_id)
            payload_rows = (
                query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        materialization = _materialize_deterministic_selector_patch_artifact(
            db,
            request,
            repair_request,
            crawler,
            payload_rows[:bounded_limit],
            max_source_bytes=source_byte_limit,
            max_candidate_selectors=selector_limit,
        )
        patch_profile: dict[str, object] | None = None
        recorded_count = 0
        already_recorded_count = 0
        if materialization["materialization_status"] == "selector_patch_artifact_materialized":
            patch_payload = materialization.get("private_patch_payload")
            patch_json = patch_payload if isinstance(patch_payload, dict) else {}
            patch_bytes = json.dumps(patch_json, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            patch_digest = "sha256:" + hashlib.sha256(patch_bytes).hexdigest()
            patch_storage_key = _deterministic_selector_patch_storage_key(
                request,
                patch_digest=patch_digest,
            )
            storage = build_artifact_storage()
            put_bytes = getattr(storage, "put_bytes", None)
            if not callable(put_bytes):
                raise ValueError("artifact storage backend must implement put_bytes")
            put_bytes(patch_storage_key, patch_bytes, content_type="application/json")
            row = _selector_patch_artifact_row_from_request(
                request,
                patch_storage_key=patch_storage_key,
                patch_digest=patch_digest,
                patch_size_bytes=len(patch_bytes),
                patch_content_type="application/json",
                patch_schema_version="generated-site-crawler-selector-patch-v1",
            )
            existing = (
                db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
                .filter(GeneratedSiteCrawlerSelectorPatchArtifact.patch_artifact_key == row.patch_artifact_key)
                .one_or_none()
            )
            if existing is not None:
                already_recorded_count = 1
                patch_profile = _serialize_selector_patch_artifact_row(existing)
            else:
                db.add(row)
                recorded_count = 1
                patch_profile = _serialize_selector_patch_artifact_row(row)
                request.materialization_status = "selector_patch_artifact_recorded"
                request_json = getattr(request, "request_json", None)
                if not isinstance(request_json, dict):
                    request_json = {}
                request.request_json = {
                    **request_json,
                    "materialization_status": request.materialization_status,
                    "selector_patch_artifact": _selector_patch_artifact_public_json(row),
                    "selector_materialized": True,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        public_materialization = {
            key: value
            for key, value in materialization.items()
            if key != "private_patch_payload"
        }
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_MATERIALIZATION_PATCH_ARTIFACT_PROFILE,
            "source": "generated_site_crawler_selector_materialization_requests",
            "materialization_request_id": normalized_request_id,
            "proposal_id": getattr(request, "proposal_id", None),
            "approval_id": getattr(request, "approval_id", None),
            "trial_id": getattr(request, "trial_id", None),
            "request_id": getattr(request, "request_id", None),
            "site_crawler_id": getattr(request, "site_crawler_id", None),
            "generated_run_id": getattr(request, "generated_run_id", None),
            "limit": bounded_limit,
            "payload_truncated": len(payload_rows) > bounded_limit,
            "materialization_status": public_materialization["materialization_status"],
            "materialization": public_materialization,
            "recorded_patch_artifact_count": recorded_count,
            "already_recorded_patch_artifact_count": already_recorded_count,
            "patch_artifact_profile": patch_profile,
            "materialization_policy": {
                "requires_materialization_plan_recorded": True,
                "requires_matching_deterministic_selector_hash": True,
                "requires_source_artifact_evidence": True,
                "patch_artifact_body_written": recorded_count > 0 or already_recorded_count > 0,
                "patch_storage_key_returned": False,
                "patch_content_returned": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_dom_returned": False,
                "raw_url_returned": False,
                "llm_called": False,
                "crawler_updated": False,
                "auto_promotes_script": False,
            },
            "limitations": [
                "deterministic_selector_patch_artifact_materialization_only",
                "bounded_recent_source_capture_artifacts_only",
                "not_llm_call",
                "not_generated_spec_provider_call",
                "not_selector_update",
                "not_auto_script_promotion",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        materialization_request_id: int,
        patch_storage_key: str,
        patch_digest: str,
        patch_size_bytes: int,
        patch_content_type: str = "application/json",
        patch_schema_version: str = "generated-site-crawler-selector-patch-v1",
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(
            materialization_request_id,
            field_name="materialization_request_id",
        )
        normalized_storage_key = _required_text(patch_storage_key, field_name="patch_storage_key", max_length=1024)
        normalized_digest = _required_text(patch_digest, field_name="patch_digest", max_length=160)
        normalized_size = _required_positive_int(patch_size_bytes, field_name="patch_size_bytes")
        normalized_content_type = _required_text(patch_content_type, field_name="patch_content_type", max_length=120)
        normalized_schema_version = _required_text(
            patch_schema_version,
            field_name="patch_schema_version",
            max_length=96,
        )
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_PROFILE,
                "source": "removed_generated_site_crawler_selector_materialization_request_and_patch_artifact_ledgers",
                "materialization_request_id": normalized_request_id,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "materialization_request_status": "skipped_removed_ledger",
                "patch_status": "not_persisted_removed_ledger",
                "recorded_patch_artifact_count": 0,
                "already_recorded_patch_artifact_count": 0,
                "patch_artifact_profile": None,
                "patch_storage_key_hash_prefix": _plain_hash_prefix(normalized_storage_key),
                "patch_digest_prefix": _digest_prefix(normalized_digest),
                "patch_size_bytes": normalized_size,
                "patch_content_type": normalized_content_type,
                "patch_schema_version": normalized_schema_version,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_source_table": "generated_site_crawler_selector_materialization_requests",
                "removed_ledger_table_query": False,
                "artifact_policy": {
                    "requires_materialization_plan_recorded": True,
                    "patch_storage_key_returned": False,
                    "patch_content_returned": False,
                    "raw_selector_returned": False,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_materialization_request_ledger_removed",
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_artifact_not_persisted",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "not_selector_update",
                    "not_crawler_registry_update",
                    "not_generated_spec_repair_execution",
                    "not_llm_call",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        request = (
            db.query(GeneratedSiteCrawlerSelectorMaterializationRequest)
            .filter(GeneratedSiteCrawlerSelectorMaterializationRequest.id == normalized_request_id)
            .one_or_none()
        )
        if request is None:
            raise LookupError("selector materialization request not found")

        row = _selector_patch_artifact_row_from_request(
            request,
            patch_storage_key=normalized_storage_key,
            patch_digest=normalized_digest,
            patch_size_bytes=normalized_size,
            patch_content_type=normalized_content_type,
            patch_schema_version=normalized_schema_version,
        )
        existing = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.patch_artifact_key == row.patch_artifact_key)
            .one_or_none()
        )
        recorded_count = 0
        already_recorded_count = 0
        if existing is not None:
            already_recorded_count = 1
            patch_profile = _serialize_selector_patch_artifact_row(existing)
            patch_status = getattr(existing, "patch_status", None)
        else:
            db.add(row)
            recorded_count = 1
            patch_profile = _serialize_selector_patch_artifact_row(row)
            patch_status = row.patch_status
            if patch_status == "selector_patch_artifact_recorded":
                request.materialization_status = "selector_patch_artifact_recorded"
                request_json = getattr(request, "request_json", None)
                if not isinstance(request_json, dict):
                    request_json = {}
                request.request_json = {
                    **request_json,
                    "materialization_status": request.materialization_status,
                    "selector_patch_artifact": _selector_patch_artifact_public_json(row),
                    "selector_materialized": True,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "materialization_request_id": normalized_request_id,
            "proposal_id": getattr(request, "proposal_id", None),
            "approval_id": getattr(request, "approval_id", None),
            "trial_id": getattr(request, "trial_id", None),
            "request_id": getattr(request, "request_id", None),
            "site_crawler_id": getattr(request, "site_crawler_id", None),
            "materialization_request_status": getattr(request, "materialization_status", None),
            "patch_status": patch_status,
            "recorded_patch_artifact_count": recorded_count,
            "already_recorded_patch_artifact_count": already_recorded_count,
            "patch_artifact_profile": patch_profile,
            "artifact_policy": {
                "requires_materialization_plan_recorded": True,
                "patch_storage_key_returned": False,
                "patch_content_returned": False,
                "raw_selector_returned": False,
                "selector_update_written": False,
                "crawler_updated": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
            },
            "limitations": [
                "selector_patch_artifact_metadata_ledger_only",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "not_selector_update",
                "not_crawler_registry_update",
                "not_generated_spec_repair_execution",
                "not_llm_call",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def verify_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        max_patch_bytes: int = DEFAULT_SELECTOR_PATCH_MAX_READ_BYTES,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        normalized_max_patch_bytes = _bounded_selector_patch_read_bytes(max_patch_bytes)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_VERIFICATION_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "patch_status": "skipped_removed_ledger",
                "verification_status": "skipped_removed_ledger",
                "verification": None,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "verification_policy": {
                    "patch_artifact_body_read": False,
                    "max_patch_bytes": normalized_max_patch_bytes,
                    "digest_verified": False,
                    "size_verified": False,
                    "schema_verified": False,
                    "field_selector_hash_verified": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "selector_update_written": False,
                    "crawler_updated": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_artifact_verification_skipped",
                    "bounded_private_patch_artifact_read_skipped",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "not_selector_update",
                    "not_crawler_registry_update",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")

        verification = _verify_selector_patch_artifact_bytes(row, max_patch_bytes=normalized_max_patch_bytes)
        row.verification_status = str(verification["verification_status"])
        row.verified_at = datetime.now(UTC)
        row.verification_json = verification
        if verification["verification_status"] == "verified_selector_patch_artifact":
            row.patch_status = "selector_patch_artifact_verified"
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ARTIFACT_VERIFICATION_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "patch_status": getattr(row, "patch_status", None),
            "verification_status": getattr(row, "verification_status", None),
            "verification": verification,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "verification_policy": {
                "patch_artifact_body_read": True,
                "max_patch_bytes": normalized_max_patch_bytes,
                "digest_verified": verification.get("digest_verified") is True,
                "size_verified": verification.get("size_verified") is True,
                "schema_verified": verification.get("schema_verified") is True,
                "field_selector_hash_verified": verification.get("field_selector_hash_verified") is True,
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
                "selector_update_written": False,
                "crawler_updated": False,
            },
            "limitations": [
                "selector_patch_artifact_verification_only",
                "bounded_private_patch_artifact_read",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "not_selector_update",
                "not_crawler_registry_update",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def apply_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        max_patch_bytes: int = DEFAULT_SELECTOR_PATCH_MAX_READ_BYTES,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        normalized_max_patch_bytes = _bounded_selector_patch_read_bytes(max_patch_bytes)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_APPLY_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "patch_status": "skipped_removed_ledger",
                "verification_status": "skipped_removed_ledger",
                "application_status": "skipped_removed_ledger",
                "application": None,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "application_policy": {
                    "requires_verified_selector_patch_artifact": True,
                    "crawler_field_schema_updated": False,
                    "rollback_evidence_recorded": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "removed_ledger_table_query": False,
                    "max_patch_bytes": normalized_max_patch_bytes,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_apply_skipped",
                    "verified_patch_artifact_required",
                    "not_auto_script_promotion",
                    "raw_selectors_not_returned",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(row, "site_crawler_id", None))
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")

        application = _apply_selector_patch_artifact_to_crawler(
            row,
            crawler,
            max_patch_bytes=normalized_max_patch_bytes,
        )
        public_application = _selector_patch_public_application_json(application)
        row.application_status = str(public_application["application_status"])
        row.applied_at = datetime.now(UTC)
        row.application_json = application
        if public_application["application_status"] == "applied_selector_patch_to_crawler_schema":
            row.patch_status = "selector_patch_applied_to_crawler_schema"
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_APPLY_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "patch_status": getattr(row, "patch_status", None),
            "verification_status": getattr(row, "verification_status", None),
            "application_status": getattr(row, "application_status", None),
            "application": public_application,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "application_policy": {
                "requires_verified_selector_patch_artifact": True,
                "crawler_field_schema_updated": public_application["application_status"]
                == "applied_selector_patch_to_crawler_schema",
                "rollback_evidence_recorded": public_application["application_status"]
                == "applied_selector_patch_to_crawler_schema",
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
                "auto_promotes_script": False,
                "rollback_controller": True,
            },
            "limitations": [
                "selector_patch_apply_gate_only",
                "verified_patch_artifact_required",
                "single_crawler_schema_update",
                "not_auto_script_promotion",
                "raw_selectors_not_returned",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def post_apply_trial_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        max_patch_bytes: int = DEFAULT_SELECTOR_PATCH_MAX_READ_BYTES,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        normalized_max_patch_bytes = _bounded_selector_patch_read_bytes(max_patch_bytes)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_TRIAL_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "patch_status": "skipped_removed_ledger",
                "verification_status": "skipped_removed_ledger",
                "application_status": "skipped_removed_ledger",
                "post_apply_trial_status": "skipped_removed_ledger",
                "post_apply_trial": None,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "trial_policy": {
                    "requires_applied_selector_patch": True,
                    "schema_level_trial_only": True,
                    "source_dom_trial_run": False,
                    "live_payload_trial_run": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "removed_ledger_table_query": False,
                    "max_patch_bytes": normalized_max_patch_bytes,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_post_apply_trial_skipped",
                    "not_source_dom_trial",
                    "not_live_payload_trial",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(row, "site_crawler_id", None))
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        trial = _post_apply_selector_patch_schema_trial(
            row,
            crawler,
            max_patch_bytes=normalized_max_patch_bytes,
        )
        row.post_apply_trial_status = str(trial["post_apply_trial_status"])
        row.post_apply_trialed_at = datetime.now(UTC)
        row.post_apply_trial_json = trial
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_TRIAL_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "patch_status": getattr(row, "patch_status", None),
            "verification_status": getattr(row, "verification_status", None),
            "application_status": getattr(row, "application_status", None),
            "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
            "post_apply_trial": trial,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "trial_policy": {
                "requires_applied_selector_patch": True,
                "schema_level_trial_only": True,
                "source_dom_trial_run": False,
                "live_payload_trial_run": False,
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
            },
            "limitations": [
                "post_apply_schema_trial_only",
                "not_source_dom_trial",
                "not_live_payload_trial",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def post_apply_source_trial_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        limit: int = 20,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_patch_bytes: int = DEFAULT_SELECTOR_PATCH_MAX_READ_BYTES,
        min_success_rate: float = 0.8,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        normalized_max_patch_bytes = _bounded_selector_patch_read_bytes(max_patch_bytes)
        success_threshold = _ratio(min_success_rate, field_name="min_success_rate")
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_SOURCE_TRIAL_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "generated_run_id": None,
                "limit": bounded_limit,
                "payload_truncated": False,
                "patch_status": "skipped_removed_ledger",
                "verification_status": "skipped_removed_ledger",
                "application_status": "skipped_removed_ledger",
                "post_apply_trial_status": "skipped_removed_ledger",
                "post_apply_source_trial_status": "skipped_removed_ledger",
                "post_apply_source_trial": None,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "trial_policy": {
                    "requires_schema_post_apply_trial": True,
                    "source_dom_trial_run": False,
                    "live_payload_trial_run": False,
                    "payload_body_read": False,
                    "source_capture_bytes_read": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "removed_ledger_table_query": False,
                    "max_source_bytes": source_byte_limit,
                    "max_patch_bytes": normalized_max_patch_bytes,
                    "min_success_rate": success_threshold,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_post_apply_source_trial_skipped",
                    "post_apply_source_dom_trial_not_run",
                    "not_live_payload_trial",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(row, "site_crawler_id", None))
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        payload_rows: list[GeneratedSiteCrawlerPayload] = []
        crawler_id = _optional_positive_int(getattr(row, "site_crawler_id", None), field_name="site_crawler_id")
        if crawler_id is not None:
            query = (
                db.query(GeneratedSiteCrawlerPayload)
                .filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_id)
                .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
            )
            run_id = _optional_positive_int(getattr(row, "generated_run_id", None), field_name="generated_run_id")
            if run_id is not None:
                query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_id)
            payload_rows = (
                query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        trial = _post_apply_selector_patch_source_trial(
            db,
            row,
            crawler,
            payload_rows[:bounded_limit],
            max_source_bytes=source_byte_limit,
            max_patch_bytes=normalized_max_patch_bytes,
            min_success_rate=success_threshold,
        )
        row.post_apply_source_trial_status = str(trial["post_apply_source_trial_status"])
        row.post_apply_source_trialed_at = datetime.now(UTC)
        row.post_apply_source_trial_json = trial
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_SOURCE_TRIAL_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts_source_capture_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "generated_run_id": getattr(row, "generated_run_id", None),
            "limit": bounded_limit,
            "payload_truncated": len(payload_rows) > bounded_limit,
            "patch_status": getattr(row, "patch_status", None),
            "verification_status": getattr(row, "verification_status", None),
            "application_status": getattr(row, "application_status", None),
            "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
            "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
            "post_apply_source_trial": trial,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "trial_policy": {
                "requires_schema_post_apply_trial": True,
                "source_dom_trial_run": True,
                "live_payload_trial_run": False,
                "payload_body_read": False,
                "source_capture_bytes_read": True,
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
            },
            "limitations": [
                "bounded_recent_payload_source_capture_artifacts_only",
                "post_apply_source_dom_trial_only",
                "not_live_payload_trial",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def post_apply_live_payload_trial_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        limit: int = 20,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_text_chars: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS,
        min_field_coverage_ratio: float = 0.8,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        text_char_limit = _bounded_frontier_payload_extraction_text_chars(max_text_chars)
        coverage_threshold = _ratio(min_field_coverage_ratio, field_name="min_field_coverage_ratio")
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_LIVE_PAYLOAD_TRIAL_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "generated_run_id": None,
                "limit": bounded_limit,
                "payload_truncated": False,
                "patch_status": "skipped_removed_ledger",
                "verification_status": "skipped_removed_ledger",
                "application_status": "skipped_removed_ledger",
                "post_apply_trial_status": "skipped_removed_ledger",
                "post_apply_source_trial_status": "skipped_removed_ledger",
                "post_apply_live_trial_status": "skipped_removed_ledger",
                "post_apply_live_trial": None,
                "patch_artifact_profile": None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "trial_policy": {
                    "requires_source_dom_post_apply_trial": True,
                    "live_payload_trial_run": False,
                    "source_capture_bytes_read": False,
                    "payload_extraction_dry_run": False,
                    "payload_writer_called": False,
                    "payload_body_returned": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "removed_ledger_table_query": False,
                    "max_source_bytes": source_byte_limit,
                    "max_text_chars": text_char_limit,
                    "min_field_coverage_ratio": coverage_threshold,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_post_apply_live_payload_trial_skipped",
                    "payload_writer_not_called",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "raw_selectors_not_returned",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                    "extracted_payload_body_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(row, "site_crawler_id", None))
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        payload_rows: list[GeneratedSiteCrawlerPayload] = []
        crawler_id = _optional_positive_int(getattr(row, "site_crawler_id", None), field_name="site_crawler_id")
        if crawler_id is not None:
            query = (
                db.query(GeneratedSiteCrawlerPayload)
                .filter(GeneratedSiteCrawlerPayload.site_crawler_id == crawler_id)
                .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
            )
            run_id = _optional_positive_int(getattr(row, "generated_run_id", None), field_name="generated_run_id")
            if run_id is not None:
                query = query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_id)
            payload_rows = (
                query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        trial = _post_apply_selector_patch_live_payload_trial(
            db,
            row,
            crawler,
            payload_rows[:bounded_limit],
            max_source_bytes=source_byte_limit,
            max_text_chars=text_char_limit,
            min_field_coverage_ratio=coverage_threshold,
        )
        row.post_apply_live_trial_status = str(trial["post_apply_live_trial_status"])
        row.post_apply_live_trialed_at = datetime.now(UTC)
        row.post_apply_live_trial_json = trial
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_POST_APPLY_LIVE_PAYLOAD_TRIAL_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts_live_payload_extraction_trial",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "generated_run_id": getattr(row, "generated_run_id", None),
            "limit": bounded_limit,
            "payload_truncated": len(payload_rows) > bounded_limit,
            "patch_status": getattr(row, "patch_status", None),
            "verification_status": getattr(row, "verification_status", None),
            "application_status": getattr(row, "application_status", None),
            "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
            "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
            "post_apply_live_trial_status": getattr(row, "post_apply_live_trial_status", None),
            "post_apply_live_trial": trial,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "trial_policy": {
                "requires_source_dom_post_apply_trial": True,
                "live_payload_trial_run": True,
                "source_capture_bytes_read": True,
                "payload_extraction_dry_run": True,
                "payload_writer_called": False,
                "payload_body_returned": False,
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
                "auto_promotes_script": False,
                "rollback_controller": False,
            },
            "limitations": [
                "bounded_recent_payload_source_capture_artifacts_only",
                "post_apply_live_payload_trial_dry_run_only",
                "payload_writer_not_called",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "raw_selectors_not_returned",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
                "extracted_payload_body_not_returned",
            ],
        }

    def review_selector_drift_selector_patch_promotion(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        decision: str,
        reviewer_id: str,
        review_note: str | None = None,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        normalized_decision = _required_text(decision, field_name="decision", max_length=32)
        if normalized_decision not in {"approve", "reject", "needs_repair"}:
            raise ValueError("decision must be approve, reject, or needs_repair")
        normalized_reviewer = _required_text(reviewer_id, field_name="reviewer_id", max_length=255)
        normalized_note = _optional_text(review_note, field_name="review_note", max_length=1000)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_PROMOTION_REVIEW_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "generated_run_id": None,
                "patch_status": "skipped_removed_ledger",
                "promotion_status": "not_persisted_removed_ledger",
                "promotion": None,
                "patch_artifact_profile": None,
                "reviewer_id_hash_prefix": _plain_hash_prefix(normalized_reviewer),
                "review_note_recorded": normalized_note is not None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "promotion_policy": {
                    "requires_live_payload_trial_passed": True,
                    "reviewer_decision_required": True,
                    "explicit_promotion_only": True,
                    "auto_promotes_script": False,
                    "rollback_controller": False,
                    "reviewer_id_returned": False,
                    "review_note_returned": False,
                    "raw_selector_returned": False,
                    "patch_storage_key_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_promotion_review_not_persisted",
                    "not_auto_script_promotion",
                    "not_rollback_controller",
                    "reviewer_id_not_returned",
                    "review_note_not_returned",
                    "raw_selectors_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        promotion = _selector_patch_promotion_review_summary(
            row,
            decision=normalized_decision,
            reviewer_id=normalized_reviewer,
            review_note=normalized_note,
        )
        row.promotion_status = str(promotion["promotion_status"])
        row.promotion_reviewed_at = datetime.now(UTC)
        row.promotion_json = promotion
        if promotion["promotion_status"] == "approved_for_selector_patch_promotion":
            row.patch_status = "selector_patch_promoted"
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_PROMOTION_REVIEW_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "generated_run_id": getattr(row, "generated_run_id", None),
            "patch_status": getattr(row, "patch_status", None),
            "promotion_status": getattr(row, "promotion_status", None),
            "promotion": promotion,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "promotion_policy": {
                "requires_live_payload_trial_passed": True,
                "reviewer_decision_required": True,
                "explicit_promotion_only": True,
                "auto_promotes_script": False,
                "rollback_controller": False,
                "reviewer_id_returned": False,
                "review_note_returned": False,
                "raw_selector_returned": False,
                "patch_storage_key_returned": False,
            },
            "limitations": [
                "selector_patch_promotion_review_gate_only",
                "manual_reviewer_decision_required",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "reviewer_id_not_returned",
                "review_note_not_returned",
                "raw_selectors_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def selector_patch_holdout_profile(
        self,
        db: Session,
        *,
        crawler_id: int,
        limit: int = 20,
        min_holdout_payload_count: int = 10,
        max_rejected_payload_rate: float = 0.2,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        minimum_holdout_payload_count = _required_positive_int(
            min_holdout_payload_count,
            field_name="min_holdout_payload_count",
        )
        rejected_rate_threshold = _ratio(max_rejected_payload_rate, field_name="max_rejected_payload_rate")
        run_filter = _optional_positive_int(generated_run_id, field_name="generated_run_id")
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_holdout_profile(
                site_crawler_id=normalized_crawler_id,
                generated_run_id_filter=run_filter,
                limit=bounded_limit,
                min_holdout_payload_count=minimum_holdout_payload_count,
                max_rejected_payload_rate=rejected_rate_threshold,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        patch_query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if run_filter is not None:
            patch_query = patch_query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.generated_run_id == run_filter)
        patch_rows = (
            patch_query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.applied_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        payload_query = (
            db.query(GeneratedSiteCrawlerPayload)
            .filter(GeneratedSiteCrawlerPayload.site_crawler_id == normalized_crawler_id)
        )
        if run_filter is not None:
            payload_query = payload_query.filter(GeneratedSiteCrawlerPayload.generated_run_id == run_filter)
        payload_rows = (
            payload_query.order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit + 1)
            .all()
        )
        quality_alert = self.payload_quality_alert_profile(
            db,
            limit=bounded_limit,
            site_crawler_id=normalized_crawler_id,
            generated_run_id=run_filter,
            min_payload_count=minimum_holdout_payload_count,
        )
        patch_profiles = [
            _selector_patch_holdout_patch_profile(
                row,
                payload_rows[:bounded_limit],
                min_holdout_payload_count=minimum_holdout_payload_count,
                max_rejected_payload_rate=rejected_rate_threshold,
                quality_alert_status=str(quality_alert.get("alert_status") or "unknown"),
            )
            for row in patch_rows[:bounded_limit]
        ]
        status_counts: dict[str, int] = {}
        for profile in patch_profiles:
            _increment_count(status_counts, str(profile.get("holdout_status") or "unknown"))
        if not patch_profiles:
            holdout_status = "no_selector_patch_evidence"
        elif status_counts.get("holdout_regression_risk", 0) > 0:
            holdout_status = "holdout_regression_risk"
        elif status_counts.get("holdout_ready_for_promotion_review", 0) > 0:
            holdout_status = "holdout_ready_for_promotion_review"
        else:
            holdout_status = "collecting_holdout_evidence"
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HOLDOUT_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts_and_payload_ledger",
            "site_crawler_id": normalized_crawler_id,
            "generated_run_id_filter": run_filter,
            "limit": bounded_limit,
            "patch_artifact_count": len(patch_profiles),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "sampled_payload_count": min(len(payload_rows), bounded_limit),
            "payload_truncated": len(payload_rows) > bounded_limit,
            "holdout_status": holdout_status,
            "holdout_status_counts": dict(sorted(status_counts.items())),
            "quality_alert_summary": {
                "alert_status": quality_alert.get("alert_status"),
                "alert_counts": quality_alert.get("alert_counts"),
                "sampled_payload_count": quality_alert.get("sampled_payload_count"),
            },
            "thresholds": {
                "min_holdout_payload_count": minimum_holdout_payload_count,
                "max_rejected_payload_rate": rejected_rate_threshold,
            },
            "patch_profiles": patch_profiles,
            "experiment_policy": {
                "read_model": "bounded_recent_patch_and_payload_ledger_rows",
                "shadow_evaluation": True,
                "holdout_evaluation": True,
                "ab_traffic_mutation": False,
                "payload_body_read": False,
                "source_capture_bytes_read": False,
                "automatic_promotion": False,
                "automatic_rollback": False,
                "raw_selector_returned": False,
                "patch_storage_key_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "metadata_only_selector_patch_holdout_profile",
                "bounded_recent_patch_artifacts_only",
                "bounded_recent_payload_rows_only",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "not_holdout_dataset_store",
                "not_auto_script_promotion",
                "not_rollback_controller",
                "payload_body_not_read",
                "source_capture_bytes_not_read",
                "raw_selectors_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_auto_promotion_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        limit: int = 20,
        min_holdout_payload_count: int = 10,
        max_rejected_payload_rate: float = 0.2,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        if _is_sqlalchemy_session(db):
            holdout = _removed_selector_patch_holdout_profile(
                site_crawler_id=normalized_crawler_id,
                generated_run_id_filter=_optional_positive_int(generated_run_id, field_name="generated_run_id"),
                limit=_bounded_limit(limit),
                min_holdout_payload_count=_required_positive_int(
                    min_holdout_payload_count,
                    field_name="min_holdout_payload_count",
                ),
                max_rejected_payload_rate=_ratio(
                    max_rejected_payload_rate,
                    field_name="max_rejected_payload_rate",
                ),
            )
            return _removed_selector_patch_auto_promotion_result(
                site_crawler_id=normalized_crawler_id,
                apply=should_apply,
                holdout=holdout,
            )
        holdout = self.selector_patch_holdout_profile(
            db,
            crawler_id=normalized_crawler_id,
            limit=limit,
            min_holdout_payload_count=min_holdout_payload_count,
            max_rejected_payload_rate=max_rejected_payload_rate,
            generated_run_id=generated_run_id,
        )
        candidate_profile = _selector_patch_auto_promotion_candidate(holdout)
        controller_decision = "no_promotable_selector_patch"
        promotion: dict[str, object] | None = None
        promoted_patch_artifact_count = 0
        if candidate_profile is not None:
            controller_decision = "promotion_recommended"
            if should_apply:
                patch_artifact_id = _required_positive_int(
                    candidate_profile.get("patch_artifact_id"),
                    field_name="patch_artifact_id",
                )
                row = (
                    db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
                    .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == patch_artifact_id)
                    .one_or_none()
                )
                if row is None:
                    raise LookupError("selector patch artifact not found")
                promotion = _selector_patch_promotion_review_summary(
                    row,
                    decision="approve",
                    reviewer_id="selector-patch-auto-promotion-controller",
                    review_note="holdout profile met auto promotion policy",
                )
                row.promotion_status = str(promotion["promotion_status"])
                row.promotion_reviewed_at = datetime.now(UTC)
                row.promotion_json = {
                    **promotion,
                    "auto_promotion_controller": True,
                    "holdout_status": candidate_profile.get("holdout_status"),
                    "holdout_payload_count": candidate_profile.get("holdout_payload_count"),
                    "raw_reviewer_id_returned": False,
                    "review_note_returned": False,
                }
                if promotion["promotion_status"] == "approved_for_selector_patch_promotion":
                    row.patch_status = "selector_patch_promoted"
                    promoted_patch_artifact_count = 1
                    controller_decision = "promotion_applied"
                else:
                    controller_decision = "promotion_blocked"
                commit = getattr(db, "commit", None)
                if callable(commit):
                    commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_AUTO_PROMOTION_PROFILE,
            "source": "selector_patch_holdout_profile",
            "site_crawler_id": normalized_crawler_id,
            "generated_run_id_filter": holdout.get("generated_run_id_filter"),
            "apply": should_apply,
            "controller_decision": controller_decision,
            "promoted_patch_artifact_count": promoted_patch_artifact_count,
            "candidate_patch_profile": candidate_profile,
            "promotion": promotion,
            "holdout_summary": {
                "holdout_status": holdout.get("holdout_status"),
                "holdout_status_counts": holdout.get("holdout_status_counts"),
                "patch_artifact_count": holdout.get("patch_artifact_count"),
                "sampled_payload_count": holdout.get("sampled_payload_count"),
                "quality_alert_summary": holdout.get("quality_alert_summary"),
                "thresholds": holdout.get("thresholds"),
            },
            "promotion_policy": {
                "requires_holdout_ready": True,
                "requires_live_payload_trial_passed": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "automatic_promotion_controller": True,
                "ab_traffic_mutation": False,
                "shadow_payload_replay": False,
                "payload_body_read": False,
                "source_capture_bytes_read": False,
                "reviewer_id_returned": False,
                "review_note_returned": False,
                "raw_selector_returned": False,
                "patch_storage_key_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_auto_promotion_controller",
                "explicit_apply_required",
                "depends_on_metadata_only_holdout_profile",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "not_holdout_dataset_store",
                "not_llm_materializer",
                "not_script_registry_promotion",
                "payload_body_not_read",
                "source_capture_bytes_not_read",
                "reviewer_id_not_returned",
                "review_note_not_returned",
                "raw_selectors_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_registry_promotion_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        patch_artifact_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        normalized_patch_artifact_id = _optional_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_registry_promotion_result(
                site_crawler_id=normalized_crawler_id,
                patch_artifact_id_filter=normalized_patch_artifact_id,
                limit=bounded_limit,
                apply=should_apply,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if normalized_patch_artifact_id is not None:
            query = query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
        patch_rows = (
            query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.promotion_reviewed_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        candidate = _selector_patch_registry_promotion_candidate(patch_rows[:bounded_limit])
        registry_summary = None
        controller_decision = "no_promoted_selector_patch"
        registry_updated_count = 0
        if candidate is not None:
            registry_summary = _selector_patch_registry_promotion_summary(candidate, crawler)
            controller_decision = "registry_promotion_recommended"
            if should_apply:
                _apply_selector_patch_registry_promotion(crawler, registry_summary)
                registry_updated_count = 1
                controller_decision = "registry_promotion_applied"
                commit = getattr(db, "commit", None)
                if callable(commit):
                    commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_REGISTRY_PROMOTION_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts_and_generated_site_crawlers",
            "site_crawler_id": normalized_crawler_id,
            "patch_artifact_id_filter": normalized_patch_artifact_id,
            "limit": bounded_limit,
            "patch_artifact_count": min(len(patch_rows), bounded_limit),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "apply": should_apply,
            "controller_decision": controller_decision,
            "registry_updated_count": registry_updated_count,
            "candidate_patch_profile": registry_summary,
            "crawler_registry_summary": {
                "status": getattr(crawler, "status", None),
                "deployment_status": getattr(crawler, "deployment_status", None),
                "schedule_status": getattr(crawler, "schedule_status", None),
                "review_status": getattr(crawler, "review_status", None),
                "field_schema_hash_prefix": _schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
                "metadata_hash_prefix": _stable_hash_prefix(
                    json.dumps(getattr(crawler, "metadata_json", None) or {}, sort_keys=True, default=str)
                ),
            },
            "registry_promotion_policy": {
                "requires_selector_patch_promoted": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "writes_crawler_metadata": should_apply and registry_updated_count > 0,
                "updates_script_registry": False,
                "updates_script_source": False,
                "changes_deployment_status": False,
                "changes_schedule_status": False,
                "payload_body_read": False,
                "raw_selector_returned": False,
                "patch_storage_key_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_registry_promotion_controller",
                "explicit_apply_required",
                "metadata_checkpoint_only",
                "not_script_registry_promotion",
                "not_script_source_update",
                "not_deployment_rollout",
                "not_schedule_activation",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "payload_body_not_read",
                "raw_selectors_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_script_registry_activation_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        patch_artifact_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        normalized_patch_artifact_id = _optional_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_script_registry_activation_result(
                site_crawler_id=normalized_crawler_id,
                patch_artifact_id_filter=normalized_patch_artifact_id,
                limit=bounded_limit,
                apply=should_apply,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.id == getattr(crawler, "script_id", None))
            .one_or_none()
        )
        if script is None:
            raise LookupError("crawler script not found")
        query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if normalized_patch_artifact_id is not None:
            query = query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
        patch_rows = (
            query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.promotion_reviewed_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        candidate = _selector_patch_registry_promotion_candidate(patch_rows[:bounded_limit])
        candidate_summary = (
            _selector_patch_registry_promotion_summary(candidate, crawler)
            if candidate is not None
            else None
        )
        checkpoint_match = _selector_patch_registry_checkpoint_matches(crawler, candidate_summary)
        previous_status = _script_status_value(getattr(script, "status", None))
        controller_decision = "no_promoted_selector_patch"
        script_registry_updated_count = 0
        activation_summary: dict[str, object] | None = None
        if candidate_summary is not None:
            if not checkpoint_match:
                controller_decision = "registry_checkpoint_required"
            elif previous_status == ScriptStatus.ACTIVE.value and getattr(script, "is_active", True) is True:
                controller_decision = "script_registry_already_active"
                activation_summary = _selector_patch_script_registry_activation_summary(
                    script,
                    candidate_summary,
                    previous_status=previous_status,
                    activated=False,
                )
            else:
                controller_decision = "script_registry_activation_recommended"
                activation_summary = _selector_patch_script_registry_activation_summary(
                    script,
                    candidate_summary,
                    previous_status=previous_status,
                    activated=False,
                )
                if should_apply:
                    activation_summary = _apply_selector_patch_script_registry_activation(
                        script,
                        candidate_summary,
                        previous_status=previous_status,
                    )
                    script_registry_updated_count = 1
                    controller_decision = "script_registry_activation_applied"
                    commit = getattr(db, "commit", None)
                    if callable(commit):
                        commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCRIPT_REGISTRY_ACTIVATION_PROFILE,
            "source": "generated_site_crawler_selector_patch_registry_metadata_checkpoint_and_crawler_scripts",
            "site_crawler_id": normalized_crawler_id,
            "script_id": getattr(crawler, "script_id", None),
            "patch_artifact_id_filter": normalized_patch_artifact_id,
            "limit": bounded_limit,
            "patch_artifact_count": min(len(patch_rows), bounded_limit),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "apply": should_apply,
            "controller_decision": controller_decision,
            "script_registry_updated_count": script_registry_updated_count,
            "candidate_patch_profile": candidate_summary,
            "registry_checkpoint_match": checkpoint_match,
            "activation": activation_summary,
            "script_registry_summary": {
                "script_id": getattr(script, "id", None),
                "previous_status": previous_status,
                "current_status": _script_status_value(getattr(script, "status", None)),
                "is_active": getattr(script, "is_active", None),
                "reviewed": getattr(script, "reviewed_at", None) is not None,
                "script_path_hash_prefix": _stable_hash_prefix(str(getattr(script, "script_path", ""))),
                "raw_script_path_returned": False,
                "review_note_returned": False,
            },
            "script_registry_activation_policy": {
                "requires_selector_patch_promoted": True,
                "requires_registry_metadata_checkpoint": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "updates_script_registry": should_apply and script_registry_updated_count > 0,
                "updates_script_source": False,
                "changes_crawler_deployment_status": False,
                "changes_crawler_schedule_status": False,
                "payload_body_read": False,
                "raw_selector_returned": False,
                "raw_script_path_returned": False,
                "patch_storage_key_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_script_registry_activation_controller",
                "explicit_apply_required",
                "requires_registry_metadata_checkpoint",
                "script_registry_status_only",
                "not_script_source_update",
                "not_deployment_rollout",
                "not_schedule_activation",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "payload_body_not_read",
                "raw_selectors_not_returned",
                "raw_script_path_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_deployment_rollout_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        patch_artifact_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        normalized_patch_artifact_id = _optional_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_deployment_rollout_result(
                site_crawler_id=normalized_crawler_id,
                patch_artifact_id_filter=normalized_patch_artifact_id,
                limit=bounded_limit,
                apply=should_apply,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.id == getattr(crawler, "script_id", None))
            .one_or_none()
        )
        if script is None:
            raise LookupError("crawler script not found")
        query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if normalized_patch_artifact_id is not None:
            query = query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
        patch_rows = (
            query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.promotion_reviewed_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        candidate = _selector_patch_registry_promotion_candidate(patch_rows[:bounded_limit])
        candidate_summary = (
            _selector_patch_registry_promotion_summary(candidate, crawler)
            if candidate is not None
            else None
        )
        checkpoint_match = _selector_patch_registry_checkpoint_matches(crawler, candidate_summary)
        script_active = (
            _script_status_value(getattr(script, "status", None)) == ScriptStatus.ACTIVE.value
            and getattr(script, "is_active", True) is True
        )
        previous_deployment_status = _low_cardinality_value(
            getattr(crawler, "deployment_status", None),
            fallback="unknown",
        )
        controller_decision = "no_promoted_selector_patch"
        deployment_updated_count = 0
        rollout_summary: dict[str, object] | None = None
        if candidate_summary is not None:
            if not checkpoint_match:
                controller_decision = "registry_checkpoint_required"
            elif not script_active:
                controller_decision = "script_registry_activation_required"
            elif previous_deployment_status == "deployed":
                controller_decision = "crawler_already_deployed"
                rollout_summary = _selector_patch_deployment_rollout_summary(
                    crawler,
                    candidate_summary,
                    previous_deployment_status=previous_deployment_status,
                    deployed=False,
                )
            else:
                controller_decision = "deployment_rollout_recommended"
                rollout_summary = _selector_patch_deployment_rollout_summary(
                    crawler,
                    candidate_summary,
                    previous_deployment_status=previous_deployment_status,
                    deployed=False,
                )
                if should_apply:
                    rollout_summary = _apply_selector_patch_deployment_rollout(
                        crawler,
                        candidate_summary,
                        previous_deployment_status=previous_deployment_status,
                    )
                    deployment_updated_count = 1
                    controller_decision = "deployment_rollout_applied"
                    commit = getattr(db, "commit", None)
                    if callable(commit):
                        commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_DEPLOYMENT_ROLLOUT_PROFILE,
            "source": "selector_patch_registry_checkpoint_script_registry_and_generated_site_crawler",
            "site_crawler_id": normalized_crawler_id,
            "script_id": getattr(crawler, "script_id", None),
            "patch_artifact_id_filter": normalized_patch_artifact_id,
            "limit": bounded_limit,
            "patch_artifact_count": min(len(patch_rows), bounded_limit),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "apply": should_apply,
            "controller_decision": controller_decision,
            "deployment_updated_count": deployment_updated_count,
            "candidate_patch_profile": candidate_summary,
            "registry_checkpoint_match": checkpoint_match,
            "script_active": script_active,
            "rollout": rollout_summary,
            "crawler_deployment_summary": {
                "status": getattr(crawler, "status", None),
                "previous_deployment_status": previous_deployment_status,
                "current_deployment_status": getattr(crawler, "deployment_status", None),
                "schedule_status": getattr(crawler, "schedule_status", None),
                "review_status": getattr(crawler, "review_status", None),
                "metadata_hash_prefix": _stable_hash_prefix(
                    json.dumps(getattr(crawler, "metadata_json", None) or {}, sort_keys=True, default=str)
                ),
            },
            "deployment_rollout_policy": {
                "requires_selector_patch_promoted": True,
                "requires_registry_metadata_checkpoint": True,
                "requires_script_registry_active": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "changes_crawler_deployment_status": should_apply and deployment_updated_count > 0,
                "changes_crawler_schedule_status": False,
                "updates_script_source": False,
                "starts_worker_process": False,
                "calls_external_deployer": False,
                "payload_body_read": False,
                "raw_selector_returned": False,
                "raw_script_path_returned": False,
                "patch_storage_key_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_deployment_rollout_controller",
                "explicit_apply_required",
                "requires_registry_metadata_checkpoint",
                "requires_script_registry_active",
                "crawler_deployment_status_only",
                "not_script_source_update",
                "not_schedule_activation",
                "not_worker_process_start",
                "not_external_deployment_system",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "payload_body_not_read",
                "raw_selectors_not_returned",
                "raw_script_path_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_schedule_activation_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        patch_artifact_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        normalized_patch_artifact_id = _optional_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_schedule_activation_result(
                site_crawler_id=normalized_crawler_id,
                patch_artifact_id_filter=normalized_patch_artifact_id,
                limit=bounded_limit,
                apply=should_apply,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.id == getattr(crawler, "script_id", None))
            .one_or_none()
        )
        if script is None:
            raise LookupError("crawler script not found")
        query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if normalized_patch_artifact_id is not None:
            query = query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
        patch_rows = (
            query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.promotion_reviewed_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        candidate = _selector_patch_registry_promotion_candidate(patch_rows[:bounded_limit])
        candidate_summary = (
            _selector_patch_registry_promotion_summary(candidate, crawler)
            if candidate is not None
            else None
        )
        checkpoint_match = _selector_patch_registry_checkpoint_matches(crawler, candidate_summary)
        script_active = (
            _script_status_value(getattr(script, "status", None)) == ScriptStatus.ACTIVE.value
            and getattr(script, "is_active", True) is True
        )
        deployed = getattr(crawler, "deployment_status", None) == "deployed"
        previous_schedule_status = _low_cardinality_value(
            getattr(crawler, "schedule_status", None),
            fallback="unknown",
        )
        controller_decision = "no_promoted_selector_patch"
        schedule_updated_count = 0
        activation_summary: dict[str, object] | None = None
        if candidate_summary is not None:
            if not checkpoint_match:
                controller_decision = "registry_checkpoint_required"
            elif not script_active:
                controller_decision = "script_registry_activation_required"
            elif not deployed:
                controller_decision = "deployment_rollout_required"
            elif previous_schedule_status == "active":
                controller_decision = "crawler_schedule_already_active"
                activation_summary = _selector_patch_schedule_activation_summary(
                    crawler,
                    candidate_summary,
                    previous_schedule_status=previous_schedule_status,
                    activated=False,
                )
            else:
                controller_decision = "schedule_activation_recommended"
                activation_summary = _selector_patch_schedule_activation_summary(
                    crawler,
                    candidate_summary,
                    previous_schedule_status=previous_schedule_status,
                    activated=False,
                )
                if should_apply:
                    activation_summary = _apply_selector_patch_schedule_activation(
                        crawler,
                        candidate_summary,
                        previous_schedule_status=previous_schedule_status,
                    )
                    schedule_updated_count = 1
                    controller_decision = "schedule_activation_applied"
                    commit = getattr(db, "commit", None)
                    if callable(commit):
                        commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_ACTIVATION_PROFILE,
            "source": "selector_patch_rollout_checkpoint_and_generated_site_crawler_schedule_status",
            "site_crawler_id": normalized_crawler_id,
            "script_id": getattr(crawler, "script_id", None),
            "patch_artifact_id_filter": normalized_patch_artifact_id,
            "limit": bounded_limit,
            "patch_artifact_count": min(len(patch_rows), bounded_limit),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "apply": should_apply,
            "controller_decision": controller_decision,
            "schedule_updated_count": schedule_updated_count,
            "candidate_patch_profile": candidate_summary,
            "registry_checkpoint_match": checkpoint_match,
            "script_active": script_active,
            "deployment_status_deployed": deployed,
            "activation": activation_summary,
            "crawler_schedule_summary": {
                "status": getattr(crawler, "status", None),
                "deployment_status": getattr(crawler, "deployment_status", None),
                "previous_schedule_status": previous_schedule_status,
                "current_schedule_status": getattr(crawler, "schedule_status", None),
                "review_status": getattr(crawler, "review_status", None),
                "next_due_at": getattr(crawler, "next_due_at", None).isoformat()
                if isinstance(getattr(crawler, "next_due_at", None), datetime)
                else None,
                "metadata_hash_prefix": _stable_hash_prefix(
                    json.dumps(getattr(crawler, "metadata_json", None) or {}, sort_keys=True, default=str)
                ),
            },
            "schedule_activation_policy": {
                "requires_selector_patch_promoted": True,
                "requires_registry_metadata_checkpoint": True,
                "requires_script_registry_active": True,
                "requires_deployment_status_deployed": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "changes_crawler_schedule_status": should_apply and schedule_updated_count > 0,
                "enqueues_schedule_request": False,
                "claims_worker_request": False,
                "starts_worker_process": False,
                "executes_crawler": False,
                "updates_script_source": False,
                "payload_body_read": False,
                "raw_selector_returned": False,
                "raw_script_path_returned": False,
                "patch_storage_key_returned": False,
                "raw_url_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_schedule_activation_controller",
                "explicit_apply_required",
                "requires_registry_metadata_checkpoint",
                "requires_script_registry_active",
                "requires_deployment_status_deployed",
                "crawler_schedule_status_only",
                "not_schedule_request_enqueue",
                "not_worker_claim",
                "not_worker_process_start",
                "not_crawler_execution",
                "not_external_deployment_system",
                "not_ab_traffic_router",
                "not_shadow_payload_replayer",
                "payload_body_not_read",
                "raw_selectors_not_returned",
                "raw_script_path_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def selector_patch_schedule_request_enqueue_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        patch_artifact_id: int | None = None,
        limit: int = 20,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        should_apply = bool(apply)
        normalized_patch_artifact_id = _optional_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        bounded_limit = _bounded_limit(limit)
        enqueue_now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_schedule_request_enqueue_result(
                site_crawler_id=normalized_crawler_id,
                patch_artifact_id_filter=normalized_patch_artifact_id,
                limit=bounded_limit,
                apply=should_apply,
                requested_at=enqueue_now,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.id == getattr(crawler, "script_id", None))
            .one_or_none()
        )
        if script is None:
            raise LookupError("crawler script not found")
        query = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
        )
        if normalized_patch_artifact_id is not None:
            query = query.filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
        patch_rows = (
            query.order_by(
                GeneratedSiteCrawlerSelectorPatchArtifact.promotion_reviewed_at.desc(),
                GeneratedSiteCrawlerSelectorPatchArtifact.id.desc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        candidate = _selector_patch_registry_promotion_candidate(patch_rows[:bounded_limit])
        candidate_summary = (
            _selector_patch_registry_promotion_summary(candidate, crawler)
            if candidate is not None
            else None
        )
        checkpoint_match = _selector_patch_registry_checkpoint_matches(crawler, candidate_summary)
        script_active = (
            _script_status_value(getattr(script, "status", None)) == ScriptStatus.ACTIVE.value
            and getattr(script, "is_active", True) is True
        )
        run_key = _site_crawler_schedule_run_key(crawler)
        blockers = _selector_patch_schedule_request_enqueue_blockers(
            crawler,
            checkpoint_match=checkpoint_match,
            script_active=script_active,
            candidate_summary=candidate_summary,
            now=enqueue_now,
        )
        existing = None
        if not blockers:
            existing = (
                db.query(GeneratedCrawlerAutomationRequest)
                .filter(GeneratedCrawlerAutomationRequest.run_key == run_key)
                .one_or_none()
            )
        controller_decision = "schedule_request_enqueue_blocked"
        request_status = "blocked"
        inserted_request_count = 0
        already_recorded_request_count = 0
        row = None
        if candidate_summary is None:
            controller_decision = "no_promoted_selector_patch"
        elif blockers:
            controller_decision = "schedule_request_enqueue_blocked"
        elif existing is not None:
            controller_decision = "schedule_request_already_recorded"
            request_status = "already_recorded"
            already_recorded_request_count = 1
            row = existing
        else:
            controller_decision = "schedule_request_enqueue_recommended"
            request_status = "would_insert"
            if should_apply:
                row = GeneratedCrawlerAutomationRequest(
                    run_key=run_key,
                    script_id=_required_positive_int(getattr(crawler, "script_id", None), field_name="script_id"),
                    latest_run_id=_optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id"),
                    automation_kind="schedule",
                    automation_status="site_crawler_schedule_due",
                    deployment_status=_optional_text(
                        getattr(crawler, "deployment_status", None),
                        field_name="deployment_status",
                        max_length=64,
                    )
                    or "unknown",
                    trigger="selector_patch_schedule_activation_next_due_at",
                    request_status="pending",
                    request_json=_site_crawler_schedule_request_json(
                        crawler=crawler,
                        run_key=run_key,
                        requested_at=enqueue_now,
                    ),
                )
                db.add(row)
                flush = getattr(db, "flush", None)
                if callable(flush):
                    flush()
                inserted_request_count = 1
                request_status = "inserted"
                controller_decision = "schedule_request_enqueued"
                commit = getattr(db, "commit", None)
                if callable(commit):
                    commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_REQUEST_ENQUEUE_PROFILE,
            "source": "selector_patch_schedule_activation_and_generated_crawler_automation_requests",
            "site_crawler_id": normalized_crawler_id,
            "script_id": getattr(crawler, "script_id", None),
            "patch_artifact_id_filter": normalized_patch_artifact_id,
            "limit": bounded_limit,
            "patch_artifact_count": min(len(patch_rows), bounded_limit),
            "patch_artifacts_truncated": len(patch_rows) > bounded_limit,
            "apply": should_apply,
            "controller_decision": controller_decision,
            "inserted_request_count": inserted_request_count,
            "already_recorded_request_count": already_recorded_request_count,
            "candidate_patch_profile": candidate_summary,
            "registry_checkpoint_match": checkpoint_match,
            "script_active": script_active,
            "blockers": blockers,
            "request": _serialize_site_crawler_schedule_request(
                crawler=crawler,
                request=row,
                request_status=request_status,
                blockers=blockers,
            ),
            "schedule_request_enqueue_policy": {
                "requires_selector_patch_promoted": True,
                "requires_registry_metadata_checkpoint": True,
                "requires_script_registry_active": True,
                "requires_deployment_status_deployed": True,
                "requires_schedule_status_active": True,
                "requires_next_due_at_lte_now": True,
                "explicit_apply_required": True,
                "dry_run_default": True,
                "creates_automation_request": should_apply and inserted_request_count > 0,
                "claims_worker_request": False,
                "starts_worker_process": False,
                "executes_crawler": False,
                "advances_next_due_at": False,
                "raw_urls_returned": False,
                "raw_selector_returned": False,
                "patch_storage_key_returned": False,
            },
            "limitations": [
                "single_shot_selector_patch_schedule_request_enqueue_controller",
                "explicit_apply_required",
                "requires_schedule_status_active",
                "requires_next_due_at_lte_now",
                "automation_request_enqueue_only",
                "not_worker_claim",
                "not_worker_process_start",
                "not_crawler_execution",
                "not_cursor_advancement",
                "raw_selectors_not_returned",
                "patch_storage_key_not_returned",
                "raw_urls_not_returned",
                "raw_field_values_not_returned",
            ],
        }

    def rollback_selector_drift_selector_patch_artifact(
        self,
        db: Session,
        *,
        patch_artifact_id: int,
        reviewer_id: str,
        rollback_reason: str | None = None,
    ) -> dict[str, object]:
        normalized_patch_artifact_id = _required_positive_int(
            patch_artifact_id,
            field_name="patch_artifact_id",
        )
        normalized_reviewer = _required_text(reviewer_id, field_name="reviewer_id", max_length=255)
        normalized_reason = _optional_text(rollback_reason, field_name="rollback_reason", max_length=1000)
        if _is_sqlalchemy_session(db):
            return {
                "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ROLLBACK_PROFILE,
                "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
                "patch_artifact_id": normalized_patch_artifact_id,
                "materialization_request_id": None,
                "proposal_id": None,
                "approval_id": None,
                "trial_id": None,
                "request_id": None,
                "site_crawler_id": None,
                "generated_run_id": None,
                "patch_status": "skipped_removed_ledger",
                "rollback_status": "skipped_removed_ledger",
                "rollback": None,
                "patch_artifact_profile": None,
                "reviewer_id_hash_prefix": _plain_hash_prefix(normalized_reviewer),
                "rollback_reason_recorded": normalized_reason is not None,
                "ledger_table": None,
                "removed_table": "generated_site_crawler_selector_patch_artifacts",
                "removed_ledger_table_query": False,
                "rollback_policy": {
                    "requires_applied_selector_patch": True,
                    "requires_private_previous_schema_snapshot": True,
                    "requires_current_schema_hash_match": True,
                    "crawler_field_schema_restored": False,
                    "reviewer_id_returned": False,
                    "rollback_reason_returned": False,
                    "raw_selector_returned": False,
                    "raw_selector_patch_artifact_returned": False,
                    "patch_storage_key_returned": False,
                    "removed_ledger_table_query": False,
                },
                "limitations": [
                    "generated_site_crawler_selector_patch_artifact_ledger_removed",
                    "selector_patch_rollback_skipped",
                    "manual_reviewer_required",
                    "reviewer_id_not_returned",
                    "rollback_reason_not_returned",
                    "raw_selectors_not_returned",
                    "raw_selector_patch_artifact_not_returned",
                    "patch_storage_key_not_returned",
                    "raw_field_values_not_returned",
                    "raw_dom_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        row = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.id == normalized_patch_artifact_id)
            .one_or_none()
        )
        if row is None:
            raise LookupError("selector patch artifact not found")
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == getattr(row, "site_crawler_id", None))
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        rollback = _rollback_selector_patch_application(
            row,
            crawler,
            reviewer_id=normalized_reviewer,
            rollback_reason=normalized_reason,
        )
        row.rollback_status = str(rollback["rollback_status"])
        row.rolled_back_at = datetime.now(UTC)
        row.rollback_json = rollback
        if rollback["rollback_status"] == "rolled_back_selector_patch":
            row.patch_status = "selector_patch_rolled_back"
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_ROLLBACK_PROFILE,
            "source": "generated_site_crawler_selector_patch_artifacts",
            "patch_artifact_id": normalized_patch_artifact_id,
            "materialization_request_id": getattr(row, "materialization_request_id", None),
            "proposal_id": getattr(row, "proposal_id", None),
            "approval_id": getattr(row, "approval_id", None),
            "trial_id": getattr(row, "trial_id", None),
            "request_id": getattr(row, "request_id", None),
            "site_crawler_id": getattr(row, "site_crawler_id", None),
            "generated_run_id": getattr(row, "generated_run_id", None),
            "patch_status": getattr(row, "patch_status", None),
            "rollback_status": getattr(row, "rollback_status", None),
            "rollback": rollback,
            "patch_artifact_profile": _serialize_selector_patch_artifact_row(row),
            "rollback_policy": {
                "requires_applied_selector_patch": True,
                "requires_private_previous_schema_snapshot": True,
                "requires_current_schema_hash_match": True,
                "crawler_field_schema_restored": rollback["rollback_status"] == "rolled_back_selector_patch",
                "reviewer_id_returned": False,
                "rollback_reason_returned": False,
                "raw_selector_returned": False,
                "raw_selector_patch_artifact_returned": False,
                "patch_storage_key_returned": False,
            },
            "limitations": [
                "selector_patch_rollback_gate_only",
                "manual_reviewer_required",
                "single_crawler_schema_restore",
                "not_automatic_health_triggered_rollback",
                "reviewer_id_not_returned",
                "rollback_reason_not_returned",
                "raw_selectors_not_returned",
                "raw_selector_patch_artifact_not_returned",
                "patch_storage_key_not_returned",
                "raw_field_values_not_returned",
                "raw_dom_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def selector_patch_health_rollback_controller(
        self,
        db: Session,
        *,
        crawler_id: int,
        apply: bool = False,
        limit: int = 20,
        min_payload_count: int = 3,
        generated_run_id: int | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        normalized_run_id = (
            _optional_positive_int(generated_run_id, field_name="generated_run_id")
            if generated_run_id is not None
            else None
        )
        if _is_sqlalchemy_session(db):
            return _removed_selector_patch_health_rollback_result(
                site_crawler_id=normalized_crawler_id,
                generated_run_id_filter=normalized_run_id,
                limit=bounded_limit,
                apply=bool(apply),
                min_payload_count=min_payload_count,
            )
        crawler = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.id == normalized_crawler_id)
            .one_or_none()
        )
        if crawler is None:
            raise LookupError("generated site crawler not found")
        quality_alert = self.payload_quality_alert_profile(
            db,
            limit=bounded_limit,
            site_crawler_id=normalized_crawler_id,
            generated_run_id=normalized_run_id,
            min_payload_count=min_payload_count,
        )
        patch_rows = (
            db.query(GeneratedSiteCrawlerSelectorPatchArtifact)
            .filter(GeneratedSiteCrawlerSelectorPatchArtifact.site_crawler_id == normalized_crawler_id)
            .all()
        )
        candidate = _selector_patch_health_rollback_candidate_row(patch_rows)
        decision = _selector_patch_health_rollback_decision(
            quality_alert,
            candidate=candidate,
            apply=bool(apply),
        )
        rollback: dict[str, object] | None = None
        if decision["controller_decision"] == "rollback_applied" and candidate is not None:
            rollback = _rollback_selector_patch_application(
                candidate,
                crawler,
                reviewer_id="selector-patch-health-rollback-controller",
                rollback_reason=str(decision["rollback_reason"]),
            )
            candidate.rollback_status = str(rollback["rollback_status"])
            candidate.rolled_back_at = datetime.now(UTC)
            candidate.rollback_json = rollback
            if rollback["rollback_status"] == "rolled_back_selector_patch":
                candidate.patch_status = "selector_patch_rolled_back"
            else:
                decision["controller_decision"] = "rollback_blocked"
                decision["findings"] = [*list(decision.get("findings", [])), *list(rollback.get("findings", []))]
        commit = getattr(db, "commit", None)
        if callable(commit) and bool(apply):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HEALTH_ROLLBACK_PROFILE,
            "source": "generated_site_crawler_payload_quality_alert_profile",
            "site_crawler_id": normalized_crawler_id,
            "generated_run_id_filter": normalized_run_id,
            "limit": bounded_limit,
            "apply": bool(apply),
            "quality_alert_status": quality_alert.get("alert_status"),
            "quality_alert_counts": quality_alert.get("alert_counts"),
            "quality_alerts": quality_alert.get("alerts"),
            "controller_decision": decision["controller_decision"],
            "recommended_action": decision["recommended_action"],
            "rollback_reason_hash_prefix": _stable_hash_prefix(str(decision["rollback_reason"])),
            "findings": decision["findings"],
            "candidate_patch_artifact_profile": (
                _serialize_selector_patch_artifact_row(candidate) if candidate is not None else None
            ),
            "rollback": rollback,
            "controller_policy": {
                "quality_signal_source": "bounded_recent_payload_quality_alert_profile",
                "critical_alert_required": True,
                "explicit_apply_required": True,
                "current_schema_hash_guard": True,
                "private_previous_schema_snapshot_required": True,
                "crawler_field_schema_restored": (
                    rollback is not None and rollback.get("rollback_status") == "rolled_back_selector_patch"
                ),
                "payload_body_read": False,
                "raw_selector_returned": False,
                "raw_field_value_returned": False,
                "raw_url_returned": False,
                "patch_storage_key_returned": False,
            },
            "limitations": [
                "single_crawler_selector_patch_health_rollback_controller",
                "bounded_recent_payload_quality_signal",
                "explicit_apply_required",
                "not_long_term_ab_test",
                "not_shadow_traffic_holdout",
                "not_llm_repair_executor",
                "payload_body_not_read",
                "raw_selectors_not_returned",
                "raw_field_values_not_returned",
                "raw_urls_not_returned",
                "patch_storage_key_not_returned",
            ],
        }

    def review_site_crawler(
        self,
        db: Session,
        *,
        crawler_id: int,
        review_status: str,
        reviewer: str,
        review_note: str | None = None,
        status: str | None = None,
        schedule_status: str | None = None,
        deployment_status: str | None = None,
    ) -> dict[str, object]:
        row = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id).one_or_none()
        if row is None:
            raise LookupError("generated site crawler not found")
        row.review_status = _normalize_choice(
            review_status,
            field_name="review_status",
            allowed=ALLOWED_REVIEW_STATUSES,
        )
        row.reviewer = _required_text(reviewer, field_name="reviewer", max_length=120)
        row.review_note = _optional_text(review_note, field_name="review_note", max_length=2000)
        row.reviewed_at = datetime.now(UTC)
        if status is not None:
            row.status = _normalize_choice(status, field_name="status", allowed=ALLOWED_CRAWLER_STATUSES)
        if schedule_status is not None:
            row.schedule_status = _normalize_choice(
                schedule_status,
                field_name="schedule_status",
                allowed=ALLOWED_SCHEDULE_STATUSES,
            )
        if deployment_status is not None:
            row.deployment_status = _normalize_choice(
                deployment_status,
                field_name="deployment_status",
                allowed=ALLOWED_DEPLOYMENT_STATUSES,
            )
        db.commit()
        db.refresh(row)
        return serialize_generated_site_crawler(row)

    def frontier_result_handoff_profile(
        self,
        db: Session,
        *,
        crawler_id: int,
        limit: int = 100,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == normalized_crawler_id).one_or_none()
        if crawler is None:
            raise LookupError("generated site crawler not found")

        request_rows = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.automation_kind == "schedule")
            .filter(GeneratedCrawlerAutomationRequest.automation_status == "site_crawler_schedule_due")
            .filter(GeneratedCrawlerAutomationRequest.request_status == "completed")
            .order_by(GeneratedCrawlerAutomationRequest.completed_at.desc(), GeneratedCrawlerAutomationRequest.id.desc())
            .limit(bounded_limit * 5)
            .all()
        )
        request_profiles: list[dict[str, object]] = []
        crawl_job_ids: list[int] = []
        crawl_job_id_set: set[int] = set()
        for request in request_rows:
            if _schedule_request_crawler_id(request) != normalized_crawler_id:
                continue
            completion = getattr(request, "completion_json", None)
            summary = completion.get("summary") if isinstance(completion, dict) else None
            crawl_job_id = _optional_positive_int(
                summary.get("crawl_job_id") if isinstance(summary, dict) else None,
                field_name="crawl_job_id",
            )
            if crawl_job_id is not None and crawl_job_id not in crawl_job_id_set:
                crawl_job_id_set.add(crawl_job_id)
                crawl_job_ids.append(crawl_job_id)
            request_profiles.append(
                {
                    "request_id": getattr(request, "id", None),
                    "run_key": getattr(request, "run_key", None),
                    "completion_status": getattr(request, "completion_status", None),
                    "completed_at": _datetime_iso(getattr(request, "completed_at", None)),
                    "crawl_job_id": crawl_job_id,
                    "frontier_job_created": (
                        summary.get("frontier_job_created") if isinstance(summary, dict) else None
                    ),
                }
            )
            if len(request_profiles) >= bounded_limit:
                break

        attempt_rows: list[FrontierAttempt] = []
        if crawl_job_ids:
            attempt_rows = (
                db.query(FrontierAttempt)
                .filter(FrontierAttempt.crawl_job_id.in_(crawl_job_ids))
                .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
                .limit(bounded_limit + 1)
                .all()
            )
        attempts = attempt_rows[:bounded_limit]
        attempt_status_counts: dict[str, int] = {}
        capture_candidate_count = 0
        payload_writer_ready_count = 0
        attempt_profiles: list[dict[str, object]] = []
        for attempt in attempts:
            status = _low_cardinality_value(getattr(attempt, "status", None), fallback="unknown")
            attempt_status_counts[status] = attempt_status_counts.get(status, 0) + 1
            capture_kind, capture_id = _frontier_attempt_capture_key(attempt)
            has_capture = capture_kind is not None and capture_id is not None
            if has_capture:
                capture_candidate_count += 1
            payload_writer_ready = status in {"captured", "trial_captured"} and has_capture
            if payload_writer_ready:
                payload_writer_ready_count += 1
            attempt_profiles.append(
                {
                    "attempt_id": getattr(attempt, "id", None),
                    "crawl_job_id": getattr(attempt, "crawl_job_id", None),
                    "url_id": getattr(attempt, "url_id", None),
                    "attempt_status": status,
                    "source_capture_kind": capture_kind,
                    "source_capture_id": capture_id,
                    "payload_writer_ready": payload_writer_ready,
                    "finished_at": _datetime_iso(getattr(attempt, "finished_at", None)),
                }
            )

        return {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_RESULT_HANDOFF_PROFILE,
            "source": "generated_crawler_automation_requests_and_frontier_attempts",
            "site_crawler_id": normalized_crawler_id,
            "crawler_key": getattr(crawler, "crawler_key", None),
            "latest_run_id": getattr(crawler, "latest_run_id", None),
            "request_limit": bounded_limit,
            "request_count": len(request_profiles),
            "crawl_job_count": len(crawl_job_ids),
            "crawl_job_ids": crawl_job_ids,
            "attempt_limit": bounded_limit,
            "attempt_count": len(attempts),
            "attempt_truncated": len(attempt_rows) > bounded_limit,
            "attempt_status_counts": dict(sorted(attempt_status_counts.items())),
            "capture_candidate_count": capture_candidate_count,
            "payload_writer_ready_count": payload_writer_ready_count,
            "requests": request_profiles,
            "attempts": attempt_profiles,
            "handoff_policy": {
                "profile": "generated-site-crawler-frontier-result-to-payload-writer-handoff-policy-v1",
                "source_capture_fields": ["source_capture_kind", "source_capture_id"],
                "payload_writer_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/payloads",
                "requires_generated_run_id": True,
                "raw_urls_returned": False,
                "payload_bytes_read": False,
                "payload_written": False,
            },
            "limitations": [
                "bounded_frontier_result_handoff_profile",
                "metadata_only_attempt_scan",
                "not_payload_writer",
                "not_crawler_execution",
                "not_frontier_worker_execution",
                "not_auto_completion_reconciliation",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def frontier_payload_writer_candidate_profile(
        self,
        db: Session,
        *,
        crawler_id: int,
        limit: int = 100,
    ) -> dict[str, object]:
        handoff = self.frontier_result_handoff_profile(db, crawler_id=crawler_id, limit=limit)
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        latest_run_id = _optional_positive_int(handoff.get("latest_run_id"), field_name="latest_run_id")
        payload_rows = (
            db.query(GeneratedSiteCrawlerPayload)
            .filter(GeneratedSiteCrawlerPayload.site_crawler_id == normalized_crawler_id)
            .order_by(GeneratedSiteCrawlerPayload.created_at.desc(), GeneratedSiteCrawlerPayload.id.desc())
            .limit(bounded_limit * 5)
            .all()
        )
        existing_payload_by_capture: dict[tuple[str, int], object] = {}
        for row in payload_rows:
            capture_kind = getattr(row, "source_capture_kind", None)
            capture_id = getattr(row, "source_capture_id", None)
            if isinstance(capture_kind, str) and isinstance(capture_id, int) and not isinstance(capture_id, bool):
                existing_payload_by_capture.setdefault((capture_kind, capture_id), row)

        candidate_profiles: list[dict[str, object]] = []
        candidate_status_counts: dict[str, int] = {}
        ready_candidate_count = 0
        already_recorded_candidate_count = 0
        blocked_candidate_count = 0
        for attempt in handoff.get("attempts", []):
            if not isinstance(attempt, dict) or attempt.get("payload_writer_ready") is not True:
                continue
            capture_kind = attempt.get("source_capture_kind")
            capture_id = attempt.get("source_capture_id")
            if not isinstance(capture_kind, str) or not isinstance(capture_id, int) or isinstance(capture_id, bool):
                continue
            existing_payload = existing_payload_by_capture.get((capture_kind, capture_id))
            blockers: list[str] = []
            if latest_run_id is None:
                blockers.append("missing_latest_generated_run")
            if existing_payload is not None:
                candidate_status = "already_recorded"
                already_recorded_candidate_count += 1
            elif blockers:
                candidate_status = "blocked"
                blocked_candidate_count += 1
            else:
                candidate_status = "ready_for_payload_extraction"
                ready_candidate_count += 1
            candidate_status_counts[candidate_status] = candidate_status_counts.get(candidate_status, 0) + 1
            idempotency_key = (
                f"generated-site-crawler:{normalized_crawler_id}:frontier-attempt:"
                f"{attempt.get('attempt_id')}:capture:{capture_kind}:{capture_id}:run:{latest_run_id or 'missing'}"
            )
            candidate_profiles.append(
                {
                    "attempt_id": attempt.get("attempt_id"),
                    "crawl_job_id": attempt.get("crawl_job_id"),
                    "url_id": attempt.get("url_id"),
                    "source_capture_kind": capture_kind,
                    "source_capture_id": capture_id,
                    "generated_run_id": latest_run_id,
                    "candidate_status": candidate_status,
                    "blockers": blockers,
                    "existing_payload_id": getattr(existing_payload, "id", None) if existing_payload is not None else None,
                    "existing_payload_storage_decision": (
                        getattr(existing_payload, "storage_decision", None) if existing_payload is not None else None
                    ),
                    "idempotency_key_hash_prefix": _stable_hash_prefix(idempotency_key),
                    "idempotency_key_returned": False,
                    "payload_body_required": True,
                    "payload_writer_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/payloads",
                    "request_shape": {
                        "generated_run_id": latest_run_id,
                        "source_capture_kind": capture_kind,
                        "source_capture_id": capture_id,
                        "idempotency_key_required": True,
                        "payload_required": True,
                        "content_type_required": True,
                    },
                }
            )
            if len(candidate_profiles) >= bounded_limit:
                break

        return {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_WRITER_CANDIDATE_PROFILE,
            "source": "frontier_result_handoff_profile_and_generated_site_crawler_payloads",
            "site_crawler_id": normalized_crawler_id,
            "latest_run_id": latest_run_id,
            "candidate_limit": bounded_limit,
            "candidate_count": len(candidate_profiles),
            "ready_candidate_count": ready_candidate_count,
            "already_recorded_candidate_count": already_recorded_candidate_count,
            "blocked_candidate_count": blocked_candidate_count,
            "candidate_status_counts": dict(sorted(candidate_status_counts.items())),
            "handoff_profile": {
                "profile": handoff.get("profile"),
                "request_count": handoff.get("request_count"),
                "crawl_job_count": handoff.get("crawl_job_count"),
                "attempt_count": handoff.get("attempt_count"),
                "payload_writer_ready_count": handoff.get("payload_writer_ready_count"),
            },
            "candidates": candidate_profiles,
            "execution_policy": {
                "payload_writer_candidate_profile": True,
                "payload_body_required_from_external_extractor": True,
                "writes_payload": False,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "idempotency_key_returned": False,
            },
            "limitations": [
                "bounded_frontier_payload_writer_candidate_profile",
                "metadata_only_candidate_generation",
                "not_payload_writer",
                "not_payload_extractor",
                "payload_bytes_not_read",
                "raw_urls_not_returned",
                "idempotency_key_hash_only",
            ],
        }

    def write_next_frontier_payload_candidate(
        self,
        db: Session,
        *,
        crawler_id: int,
        limit: int = 100,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_text_chars: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS,
        apply: bool = False,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        text_char_limit = _bounded_frontier_payload_extraction_text_chars(max_text_chars)
        candidate_profile = self.frontier_payload_writer_candidate_profile(
            db,
            crawler_id=normalized_crawler_id,
            limit=bounded_limit,
        )
        ready_candidates = [
            candidate
            for candidate in candidate_profile.get("candidates", [])
            if isinstance(candidate, dict) and candidate.get("candidate_status") == "ready_for_payload_extraction"
        ]
        selected_candidate = ready_candidates[0] if ready_candidates else None
        if selected_candidate is None:
            return {
                "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
                "site_crawler_id": normalized_crawler_id,
                "execution_status": "idle_no_ready_candidate",
                "apply": bool(apply),
                "candidate_profile": {
                    "profile": candidate_profile.get("profile"),
                    "candidate_count": candidate_profile.get("candidate_count"),
                    "ready_candidate_count": candidate_profile.get("ready_candidate_count"),
                    "already_recorded_candidate_count": candidate_profile.get("already_recorded_candidate_count"),
                    "blocked_candidate_count": candidate_profile.get("blocked_candidate_count"),
                },
                "payload_written": False,
                "payload_bytes_read": False,
                "limitations": [
                    "single_frontier_payload_candidate_only",
                    "bounded_source_payload_read",
                    "baseline_text_extractor_only",
                    "not_ai_site_specific_extractor",
                    "not_worker_claim",
                    "not_background_daemon",
                    "raw_urls_not_returned",
                    "source_payload_bytes_not_returned",
                    "extracted_payload_body_not_returned",
                    "idempotency_key_not_returned",
                ],
            }

        capture_kind = str(selected_candidate["source_capture_kind"])
        capture_id = _required_positive_int(selected_candidate.get("source_capture_id"), field_name="source_capture_id")
        generated_run_id = _required_positive_int(
            selected_candidate.get("generated_run_id"),
            field_name="generated_run_id",
        )
        artifact = _source_capture_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
        if artifact is None:
            return _frontier_payload_extraction_blocked_result(
                crawler_id=normalized_crawler_id,
                apply=apply,
                selected_candidate=selected_candidate,
                execution_status="blocked_missing_source_artifact",
                source_byte_limit=source_byte_limit,
                text_char_limit=text_char_limit,
            )
        storage_path = getattr(artifact, "storage_path", None)
        if not isinstance(storage_path, str) or not storage_path.strip():
            return _frontier_payload_extraction_blocked_result(
                crawler_id=normalized_crawler_id,
                apply=apply,
                selected_candidate=selected_candidate,
                execution_status="blocked_missing_source_storage_path",
                source_byte_limit=source_byte_limit,
                text_char_limit=text_char_limit,
            )
        source_size = getattr(artifact, "size_bytes", None)
        if isinstance(source_size, int) and source_size > source_byte_limit:
            return _frontier_payload_extraction_blocked_result(
                crawler_id=normalized_crawler_id,
                apply=apply,
                selected_candidate=selected_candidate,
                execution_status="blocked_source_artifact_too_large",
                source_byte_limit=source_byte_limit,
                text_char_limit=text_char_limit,
                source_size_bytes=source_size,
            )

        storage = build_artifact_storage()
        get_bytes = getattr(storage, "get_bytes", None)
        if not callable(get_bytes):
            raise ValueError("artifact storage backend must implement get_bytes")
        source_bytes = get_bytes(storage_path)
        if len(source_bytes) > source_byte_limit:
            return _frontier_payload_extraction_blocked_result(
                crawler_id=normalized_crawler_id,
                apply=apply,
                selected_candidate=selected_candidate,
                execution_status="blocked_source_payload_too_large",
                source_byte_limit=source_byte_limit,
                text_char_limit=text_char_limit,
                source_size_bytes=len(source_bytes),
            )

        crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == normalized_crawler_id).one_or_none()
        source_digest = f"sha256:{hashlib.sha256(source_bytes).hexdigest()}"
        extracted = _frontier_capture_useful_payload(
            source_bytes,
            crawler=crawler,
            capture_kind=capture_kind,
            capture_id=capture_id,
            source_digest=source_digest,
            max_text_chars=text_char_limit,
        )
        idempotency_key = (
            f"generated-site-crawler:{normalized_crawler_id}:frontier-attempt:"
            f"{selected_candidate.get('attempt_id')}:capture:{capture_kind}:{capture_id}:run:{generated_run_id}"
        )
        extraction_summary = {
            "profile": extracted["profile"],
            "source_capture_kind": capture_kind,
            "source_capture_id": capture_id,
            "source_digest_prefix": source_digest.removeprefix("sha256:")[:16],
            "source_size_bytes": len(source_bytes),
            "payload_size_bytes": len(extracted["payload"]),
            "extracted_text_char_count": extracted["text_char_count"],
            "field_count": extracted["field_count"],
            "matched_field_count": extracted["matched_field_count"],
            "field_coverage_ratio": extracted["field_coverage_ratio"],
            "truncated": extracted["truncated"],
            "idempotency_key_hash_prefix": _stable_hash_prefix(idempotency_key),
            "idempotency_key_returned": False,
        }
        if not apply:
            return {
                "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
                "site_crawler_id": normalized_crawler_id,
                "execution_status": "dry_run_ready",
                "apply": False,
                "selected_candidate": _compact_frontier_payload_candidate(selected_candidate),
                "extraction_summary": extraction_summary,
                "payload_written": False,
                "payload_bytes_read": True,
                "payload_writer_result": None,
                "limitations": [
                    "single_frontier_payload_candidate_only",
                    "bounded_source_payload_read",
                    *_frontier_payload_extractor_limitation_markers(extracted["profile"]),
                    "dry_run_only",
                    "not_worker_claim",
                    "not_background_daemon",
                    "raw_urls_not_returned",
                    "source_payload_bytes_not_returned",
                    "extracted_payload_body_not_returned",
                    "idempotency_key_not_returned",
                ],
            }

        writer_result = self.record_useful_payload(
            db,
            crawler_id=normalized_crawler_id,
            generated_run_id=generated_run_id,
            payload=extracted["payload"],
            content_type="application/json",
            idempotency_key=idempotency_key,
            source_capture_kind=capture_kind,
            source_capture_id=capture_id,
            source_response_digest=source_digest,
            provenance={
                "profile": "generated-site-crawler-frontier-payload-extraction-provenance-v1",
                "source_capture_kind": capture_kind,
                "source_capture_id": capture_id,
                "source_digest": source_digest,
                "source_digest_prefix": source_digest.removeprefix("sha256:")[:16],
                "source_size_bytes": len(source_bytes),
                "extractor": extracted["profile"],
                "extracted_text_digest": extracted["text_digest"],
                "extracted_text_char_count": extracted["text_char_count"],
                "field_count": extracted["field_count"],
                "matched_field_count": extracted["matched_field_count"],
                "field_evidence": extracted["field_evidence"],
                "truncated": extracted["truncated"],
                "raw_source_payload_persisted": False,
                "raw_url_returned": False,
            },
        )
        return {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
            "site_crawler_id": normalized_crawler_id,
            "execution_status": "payload_writer_called",
            "apply": True,
            "selected_candidate": _compact_frontier_payload_candidate(selected_candidate),
            "extraction_summary": extraction_summary,
            "payload_written": writer_result.get("storage_decision") == "stored",
            "payload_bytes_read": True,
            "payload_writer_result": writer_result,
            "limitations": [
                "single_frontier_payload_candidate_only",
                "bounded_source_payload_read",
                *_frontier_payload_extractor_limitation_markers(extracted["profile"]),
                "not_worker_claim",
                "not_background_daemon",
                "raw_urls_not_returned",
                "source_payload_bytes_not_returned",
                "extracted_payload_body_not_returned",
                "idempotency_key_not_returned",
            ],
        }

    def acquire_payload_extraction_worker_lease(
        self,
        db: Session,
        *,
        worker_id: str,
        worker_group: str = "default",
        lease_duration_seconds: int = 30,
        heartbeat_interval_seconds: int = 10,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_worker_group = _required_text(worker_group, field_name="worker_group", max_length=96)
        duration = _bounded_worker_lease_duration_seconds(lease_duration_seconds)
        heartbeat_interval = _bounded_worker_lease_heartbeat_interval_seconds(
            heartbeat_interval_seconds,
            lease_duration_seconds=duration,
        )
        lease_now = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkerLease)
            .filter(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_group == normalized_worker_group,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_id == normalized_worker_id,
            )
            .one_or_none()
        )
        previous_generation = int(getattr(row, "lease_generation", 0) or 0) if row is not None else None
        previous_status = str(getattr(row, "status", "")) if row is not None else None
        expires_at = lease_now + timedelta(seconds=duration)
        if row is None:
            row = GeneratedSiteCrawlerPayloadExtractionWorkerLease(
                worker_id=normalized_worker_id,
                worker_id_hash_prefix=_stable_hash_prefix(normalized_worker_id),
                worker_group=normalized_worker_group,
                lease_generation=1,
                status="active",
                acquired_at=lease_now,
                renewed_at=lease_now,
                expires_at=expires_at,
                lease_duration_seconds=duration,
                heartbeat_interval_seconds=heartbeat_interval,
                transition_count=0,
                worker_json={},
            )
            db.add(row)
        else:
            row.worker_id_hash_prefix = _stable_hash_prefix(normalized_worker_id)
            row.lease_generation = int(getattr(row, "lease_generation", 0) or 0) + 1
            row.status = "active"
            row.acquired_at = lease_now
            row.renewed_at = lease_now
            row.expires_at = expires_at
            row.lease_duration_seconds = duration
            row.heartbeat_interval_seconds = heartbeat_interval
            row.transition_count = int(getattr(row, "transition_count", 0) or 0) + 1
        row.worker_json = _payload_extraction_worker_lease_metadata(
            row,
            event_status="acquired",
            observed_at=lease_now,
            previous_generation=previous_generation,
            previous_status=previous_status,
        )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_worker_lease_response(
            row,
            profile=GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_ACQUIRE_PROFILE,
            result_field="lease_result",
            result="acquired",
            observed_at=lease_now,
            previous_generation=previous_generation,
            previous_status=previous_status,
        )

    def renew_payload_extraction_worker_lease(
        self,
        db: Session,
        *,
        worker_id: str,
        lease_generation: int,
        worker_group: str = "default",
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_worker_group = _required_text(worker_group, field_name="worker_group", max_length=96)
        generation = _required_positive_int(lease_generation, field_name="lease_generation")
        lease_now = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkerLease)
            .filter(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_group == normalized_worker_group,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_id == normalized_worker_id,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.lease_generation == generation,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.status == "active",
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.expires_at > lease_now,
            )
            .one_or_none()
        )
        if row is None or not _payload_extraction_worker_lease_matches(
            row,
            worker_id=normalized_worker_id,
            worker_group=normalized_worker_group,
            lease_generation=generation,
            now=lease_now,
        ):
            return _payload_extraction_worker_lease_not_active_response(
                profile=GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RENEWAL_PROFILE,
                result_field="renewal_result",
                worker_id=normalized_worker_id,
                worker_group=normalized_worker_group,
                lease_generation=generation,
                observed_at=lease_now,
            )
        row.renewed_at = lease_now
        row.expires_at = lease_now + timedelta(seconds=int(getattr(row, "lease_duration_seconds", 30) or 30))
        row.worker_json = _payload_extraction_worker_lease_metadata(row, event_status="renewed", observed_at=lease_now)
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_worker_lease_response(
            row,
            profile=GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RENEWAL_PROFILE,
            result_field="renewal_result",
            result="renewed",
            observed_at=lease_now,
        )

    def release_payload_extraction_worker_lease(
        self,
        db: Session,
        *,
        worker_id: str,
        lease_generation: int,
        worker_group: str = "default",
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_worker_group = _required_text(worker_group, field_name="worker_group", max_length=96)
        generation = _required_positive_int(lease_generation, field_name="lease_generation")
        lease_now = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkerLease)
            .filter(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_group == normalized_worker_group,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_id == normalized_worker_id,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.lease_generation == generation,
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.status == "active",
            )
            .one_or_none()
        )
        if row is None or not _payload_extraction_worker_lease_matches(
            row,
            worker_id=normalized_worker_id,
            worker_group=normalized_worker_group,
            lease_generation=generation,
            now=lease_now,
            require_unexpired=False,
        ):
            return _payload_extraction_worker_lease_not_active_response(
                profile=GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RELEASE_PROFILE,
                result_field="release_result",
                worker_id=normalized_worker_id,
                worker_group=normalized_worker_group,
                lease_generation=generation,
                observed_at=lease_now,
            )
        previous_status = str(getattr(row, "status", "active") or "active")
        row.status = "released"
        row.renewed_at = lease_now
        row.expires_at = lease_now
        row.transition_count = int(getattr(row, "transition_count", 0) or 0) + 1
        row.worker_json = _payload_extraction_worker_lease_metadata(
            row,
            event_status="released",
            observed_at=lease_now,
            previous_generation=generation,
            previous_status=previous_status,
        )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_worker_lease_response(
            row,
            profile=GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_RELEASE_PROFILE,
            result_field="release_result",
            result="released",
            observed_at=lease_now,
            previous_generation=generation,
            previous_status=previous_status,
        )

    def expire_stale_payload_extraction_worker_leases(
        self,
        db: Session,
        *,
        limit: int = 100,
        worker_group: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_worker_lease_limit(limit)
        normalized_worker_group = (
            _required_text(worker_group, field_name="worker_group", max_length=96)
            if worker_group is not None
            else None
        )
        expire_now = now or datetime.now(UTC)
        query = db.query(GeneratedSiteCrawlerPayloadExtractionWorkerLease).filter(
            GeneratedSiteCrawlerPayloadExtractionWorkerLease.status == "active",
            GeneratedSiteCrawlerPayloadExtractionWorkerLease.expires_at <= expire_now,
        )
        if normalized_worker_group is not None:
            query = query.filter(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_group == normalized_worker_group
            )
        rows = list(
            query.order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.expires_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(bounded_limit + 1)
            .all()
        )
        expired_rows: list[GeneratedSiteCrawlerPayloadExtractionWorkerLease] = []
        for row in rows:
            expires_at = getattr(row, "expires_at", None)
            if normalized_worker_group is not None and getattr(row, "worker_group", None) != normalized_worker_group:
                continue
            if getattr(row, "status", None) == "active" and isinstance(expires_at, datetime) and expires_at <= expire_now:
                expired_rows.append(row)
        sampled_rows = expired_rows[:bounded_limit]
        expired_profiles: list[dict[str, object]] = []
        for row in sampled_rows:
            previous_status = str(getattr(row, "status", "active") or "active")
            expires_at = getattr(row, "expires_at", None)
            expired_lease_age_seconds = (
                max(0, int((expire_now - expires_at).total_seconds())) if isinstance(expires_at, datetime) else None
            )
            row.status = "expired"
            row.transition_count = int(getattr(row, "transition_count", 0) or 0) + 1
            row.worker_json = _payload_extraction_worker_lease_metadata(
                row,
                event_status="expired",
                observed_at=expire_now,
                previous_generation=int(getattr(row, "lease_generation", 0) or 0),
                previous_status=previous_status,
            )
            expired_profiles.append(
                {
                    "worker_lease_id": getattr(row, "id", None),
                    "worker_id_hash_prefix": getattr(row, "worker_id_hash_prefix", None)
                    or _stable_hash_prefix(str(getattr(row, "worker_id", "") or "")),
                    "worker_group": getattr(row, "worker_group", None),
                    "lease_generation": getattr(row, "lease_generation", None),
                    "previous_status": previous_status,
                    "status": "expired",
                    "expires_at": expires_at.isoformat() if isinstance(expires_at, datetime) else None,
                    "expired_lease_age_seconds": expired_lease_age_seconds,
                    "transition_count": getattr(row, "transition_count", None),
                    "raw_worker_identity_returned": False,
                }
            )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_EXPIRE_STALE_PROFILE,
            "source": "generated_site_crawler_payload_extraction_worker_leases",
            "as_of": expire_now.isoformat(),
            "worker_group_filter": normalized_worker_group,
            "sample_coverage": {
                "limit": bounded_limit,
                "expired_worker_lease_sampled_count": len(sampled_rows),
                "expired_worker_lease_sample_truncated": len(expired_rows) > bounded_limit,
            },
            "expired_worker_lease_count": len(sampled_rows),
            "expired_lease_profiles": expired_profiles,
            "execution_policy": {
                "metadata_only": True,
                "bounded_stale_worker_lease_scan": True,
                "lease_mutation": True,
                "work_item_claim": False,
                "worker_process_probe": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "bounded_generated_site_crawler_payload_extraction_worker_lease_expire_stale",
                "metadata_only_worker_lease_scan",
                "worker_lease_liveness_only",
                "not_work_item_claim",
                "not_worker_process_probe",
                "not_autoscaler",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
            ],
        }

    def payload_extraction_worker_lease_liveness_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        worker_group: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_worker_lease_limit(limit)
        normalized_worker_group = (
            _required_text(worker_group, field_name="worker_group", max_length=96)
            if worker_group is not None
            else None
        )
        profile_now = now or datetime.now(UTC)
        query = db.query(GeneratedSiteCrawlerPayloadExtractionWorkerLease)
        if normalized_worker_group is not None:
            query = query.filter(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.worker_group == normalized_worker_group
            )
        rows = list(
            query.order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.expires_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkerLease.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_rows = rows[:bounded_limit]
        status_counts: dict[str, int] = {}
        liveness_counts: dict[str, int] = {}
        worker_group_counts: dict[str, int] = {}
        worker_hash_counts: dict[str, int] = {}
        lease_profiles: list[dict[str, object]] = []
        for row in sampled_rows:
            profile = _payload_extraction_worker_lease_profile(row, now=profile_now)
            status = str(profile["status"])
            liveness = str(profile["liveness"])
            group = str(profile["worker_group"])
            worker_hash = str(profile["worker_id_hash_prefix"])
            status_counts[status] = status_counts.get(status, 0) + 1
            liveness_counts[liveness] = liveness_counts.get(liveness, 0) + 1
            worker_group_counts[group] = worker_group_counts.get(group, 0) + 1
            worker_hash_counts[worker_hash] = worker_hash_counts.get(worker_hash, 0) + 1
            lease_profiles.append(profile)
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_LEASE_LIVENESS_PROFILE,
            "source": "generated_site_crawler_payload_extraction_worker_leases",
            "as_of": profile_now.isoformat(),
            "worker_group_filter": normalized_worker_group,
            "sample_coverage": {
                "limit": bounded_limit,
                "sampled_worker_lease_count": len(sampled_rows),
                "worker_lease_sample_truncated": len(rows) > bounded_limit,
            },
            "status_counts": dict(sorted(status_counts.items())),
            "liveness_counts": dict(sorted(liveness_counts.items())),
            "worker_group_counts": dict(sorted(worker_group_counts.items())),
            "worker_hash_counts": dict(sorted(worker_hash_counts.items())),
            "lease_profiles": lease_profiles,
            "execution_policy": {
                "metadata_only": True,
                "lease_mutation": False,
                "work_item_claim": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "generated_site_crawler_payload_extraction_worker_lease_liveness_profile",
                "metadata_only_worker_lease_liveness_profile",
                "bounded_worker_lease_scan",
                "worker_lease_liveness_only",
                "not_work_item_claim",
                "not_worker_process_probe",
                "not_autoscaler",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
            ],
        }

    def enqueue_frontier_payload_extraction_work_items(
        self,
        db: Session,
        *,
        crawler_id: int,
        limit: int = 100,
        enqueue_run_id: str | None = None,
        worker_id: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        bounded_limit = _bounded_limit(limit)
        run_id = _optional_text(enqueue_run_id, field_name="enqueue_run_id", max_length=96) or (
            f"generated-site-crawler-payload-extraction-enqueue:"
            f"{normalized_crawler_id}:{(now or datetime.now(UTC)).strftime('%Y%m%dT%H%M%SZ')}"
        )
        normalized_worker_id = _optional_text(worker_id, field_name="worker_id", max_length=255)
        current_time = now or datetime.now(UTC)
        candidate_profile = self.frontier_payload_writer_candidate_profile(
            db,
            crawler_id=normalized_crawler_id,
            limit=bounded_limit,
        )
        inserted_count = 0
        already_recorded_count = 0
        skipped_count = 0
        work_items: list[dict[str, object]] = []
        for candidate in candidate_profile.get("candidates", []):
            if not isinstance(candidate, dict) or candidate.get("candidate_status") != "ready_for_payload_extraction":
                skipped_count += 1
                continue
            queue_key = _payload_extraction_work_item_queue_key(normalized_crawler_id, candidate)
            existing = (
                db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
                .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.queue_key == queue_key)
                .one_or_none()
            )
            if existing is not None:
                already_recorded_count += 1
                work_items.append(_serialize_payload_extraction_work_item(existing, enqueue_status="already_recorded"))
                continue
            row = GeneratedSiteCrawlerPayloadExtractionWorkItem(
                queue_key=queue_key,
                site_crawler_id=normalized_crawler_id,
                generated_run_id=_required_positive_int(candidate.get("generated_run_id"), field_name="generated_run_id"),
                attempt_id=_optional_positive_int(candidate.get("attempt_id"), field_name="attempt_id"),
                crawl_job_id=_optional_positive_int(candidate.get("crawl_job_id"), field_name="crawl_job_id"),
                url_id=_optional_positive_int(candidate.get("url_id"), field_name="url_id"),
                source_capture_kind=str(candidate["source_capture_kind"]),
                source_capture_id=_required_positive_int(candidate.get("source_capture_id"), field_name="source_capture_id"),
                status="pending",
                attempt_count=0,
                max_attempts=3,
                next_attempt_at=current_time,
                work_item_json={
                    "profile": "generated-site-crawler-payload-extraction-work-item-compact-v1",
                    "enqueue_run_id": run_id,
                    "enqueue_worker_id_hash_prefix": (
                        _stable_hash_prefix(normalized_worker_id) if normalized_worker_id is not None else None
                    ),
                    "candidate": _compact_frontier_payload_candidate(candidate),
                    "payload_writer_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/payloads",
                    "raw_urls_returned": False,
                    "idempotency_key_returned": False,
                },
            )
            db.add(row)
            flush = getattr(db, "flush", None)
            if callable(flush):
                flush()
            inserted_count += 1
            work_items.append(_serialize_payload_extraction_work_item(row, enqueue_status="inserted"))
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_ENQUEUE_PROFILE,
            "source": "frontier_payload_writer_candidate_profile",
            "site_crawler_id": normalized_crawler_id,
            "enqueue_run_id": run_id,
            "worker_id_hash_prefix": _stable_hash_prefix(normalized_worker_id) if normalized_worker_id else None,
            "candidate_limit": bounded_limit,
            "inserted_work_item_count": inserted_count,
            "already_recorded_work_item_count": already_recorded_count,
            "skipped_candidate_count": skipped_count,
            "work_items": work_items,
            "limitations": [
                "durable_payload_extraction_work_item_enqueue",
                "bounded_candidate_profile_source",
                "not_payload_extractor",
                "not_payload_writer",
                "not_claim_next",
                "raw_urls_not_returned",
                "idempotency_key_not_returned",
            ],
        }

    def claim_next_payload_extraction_work_item(
        self,
        db: Session,
        *,
        worker_id: str,
        crawler_id: int | None = None,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_crawler_id = _optional_positive_int(crawler_id, field_name="crawler_id")
        if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
            raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
        claim_now = now or datetime.now(UTC)
        lease_expires_at = claim_now + timedelta(seconds=visibility_timeout_seconds)
        query = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.status == "pending")
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.next_attempt_at <= claim_now)
        )
        if normalized_crawler_id is not None:
            query = query.filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.site_crawler_id == normalized_crawler_id)
        rows = list(
            query.order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkItem.next_attempt_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkItem.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .all()
        )
        row = rows[0] if rows else None
        if row is None:
            return _payload_extraction_work_item_claim_response(
                row=None,
                claim_next_result="no_pending_work_item",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        row.status = "claimed"
        row.claimed_by = normalized_worker_id
        row.claim_token_hash = claim_token_hash
        row.lease_expires_at = lease_expires_at
        row.attempt_count = int(getattr(row, "attempt_count", 0) or 0) + 1
        row.work_item_json = {
            **(getattr(row, "work_item_json", None) if isinstance(getattr(row, "work_item_json", None), dict) else {}),
            "active_claim": {
                "profile": "generated-site-crawler-payload-extraction-work-item-claim-v1",
                "worker_id_hash_prefix": _stable_hash_prefix(normalized_worker_id),
                "claim_token_hash_prefix": claim_token_hash[:16],
                "claimed_at": claim_now.isoformat(),
                "lease_expires_at": lease_expires_at.isoformat(),
                "claim_token_returned_once": True,
            },
        }
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_work_item_claim_response(
            row=row,
            claim_next_result="claimed",
            worker_id=normalized_worker_id,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash[:16],
            claimed_at=claim_now,
            lease_expires_at=lease_expires_at,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    def complete_payload_extraction_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        completion_status: str,
        completion_summary: dict[str, object] | None = None,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
        normalized_status = _required_text(completion_status, field_name="completion_status", max_length=32)
        if normalized_status not in {"completed", "failed", "retry"}:
            raise ValueError("completion_status must be completed, failed, or retry")
        if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        complete_now = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.id == normalized_work_item_id)
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _payload_extraction_work_item_completion_response(
                row=None,
                completion_result="not_found",
                worker_id=normalized_worker_id,
                completed_at=complete_now,
                claim_token_hash_prefix=None,
            )
        guard_status = _payload_extraction_work_item_claim_guard(
            row,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            now=complete_now,
        )
        claim_token_hash_prefix = _plain_hash_prefix(getattr(row, "claim_token_hash", None))
        if guard_status != "active":
            return _payload_extraction_work_item_completion_response(
                row=row,
                completion_result=guard_status,
                worker_id=normalized_worker_id,
                completed_at=complete_now,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        summary = _compact_payload_extraction_completion_summary(completion_summary)
        if normalized_status == "completed":
            row.status = "completed"
            row.last_result_status = str(summary.get("result_status") or "completed")
            row.last_error_kind = None
            completion_result = "completed"
        elif normalized_status == "failed":
            row.status = "failed"
            row.last_result_status = str(summary.get("result_status") or "failed")
            row.last_error_kind = _optional_low_cardinality_token(
                summary.get("error_kind"),
                field_name="completion_summary.error_kind",
                max_length=120,
            )
            completion_result = "failed"
        else:
            max_attempts = int(getattr(row, "max_attempts", 3) or 3)
            attempt_count = int(getattr(row, "attempt_count", 0) or 0)
            if attempt_count >= max_attempts:
                row.status = "failed"
                row.last_result_status = "retry_attempts_exhausted"
                row.last_error_kind = _optional_low_cardinality_token(
                    summary.get("error_kind"),
                    field_name="completion_summary.error_kind",
                    max_length=120,
                ) or "RetryAttemptsExhausted"
                completion_result = "failed"
            else:
                row.status = "pending"
                row.next_attempt_at = complete_now + timedelta(seconds=retry_delay_seconds)
                row.last_result_status = str(summary.get("result_status") or "retry_scheduled")
                row.last_error_kind = _optional_low_cardinality_token(
                    summary.get("error_kind"),
                    field_name="completion_summary.error_kind",
                    max_length=120,
                )
                completion_result = "retry"
        previous_claim_hash_prefix = claim_token_hash_prefix
        row.claimed_by = None
        row.claim_token_hash = None
        row.lease_expires_at = None
        row.work_item_json = _payload_extraction_work_item_json(
            row,
            result_status=row.last_result_status,
            completion_summary=summary,
            worker_id=normalized_worker_id,
            claim_token_hash_prefix=previous_claim_hash_prefix,
            completed_at=complete_now,
        )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return _payload_extraction_work_item_completion_response(
            row=row,
            completion_result=completion_result,
            worker_id=normalized_worker_id,
            completed_at=complete_now,
            claim_token_hash_prefix=previous_claim_hash_prefix,
        )

    def heartbeat_payload_extraction_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        worker_stage: str = "extracting",
        progress_summary: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
        normalized_worker_stage = _optional_low_cardinality_token(
            worker_stage,
            field_name="worker_stage",
            max_length=32,
        )
        if normalized_worker_stage is None:
            raise ValueError("worker_stage is required")
        compact_progress = _compact_payload_extraction_heartbeat_progress(progress_summary)
        heartbeat_at = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.id == normalized_work_item_id)
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _payload_extraction_work_item_heartbeat_response(
                row=None,
                heartbeat_result="not_found",
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                progress_summary=compact_progress,
                claim_token_hash_prefix=None,
            )
        claim_token_hash_prefix = _plain_hash_prefix(getattr(row, "claim_token_hash", None))
        guard_status = _payload_extraction_work_item_claim_guard(
            row,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            now=heartbeat_at,
        )
        if guard_status != "active":
            return _payload_extraction_work_item_heartbeat_response(
                row=row,
                heartbeat_result=guard_status,
                worker_id=normalized_worker_id,
                worker_stage=normalized_worker_stage,
                heartbeat_at=heartbeat_at,
                progress_summary=compact_progress,
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        row.work_item_json = _payload_extraction_work_item_json_with_event(
            getattr(row, "work_item_json", None),
            event_name="last_heartbeat",
            event_metadata={
                "profile": "generated-site-crawler-payload-extraction-work-item-heartbeat-metadata-v1",
                "worker_id_hash_prefix": _stable_hash_prefix(normalized_worker_id),
                "worker_stage": normalized_worker_stage,
                "heartbeat_at": heartbeat_at.isoformat(),
                "lease_expires_at": _datetime_iso(getattr(row, "lease_expires_at", None)),
                "claim_token_hash_prefix": claim_token_hash_prefix,
                "progress_summary": compact_progress,
                "execution_policy": {
                    "heartbeat_only": True,
                    "payload_bytes_read": False,
                    "lease_renewal": False,
                    "raw_claim_token_persisted": False,
                },
            },
        )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_work_item_heartbeat_response(
            row=row,
            heartbeat_result="recorded",
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_at=heartbeat_at,
            progress_summary=compact_progress,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    def renew_payload_extraction_work_item_claim(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
        timeout_seconds = _bounded_visibility_timeout_seconds(visibility_timeout_seconds)
        renewed_at = now or datetime.now(UTC)
        next_lease_expires_at = renewed_at + timedelta(seconds=timeout_seconds)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.id == normalized_work_item_id)
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _payload_extraction_work_item_renewal_response(
                row=None,
                renewal_result="not_found",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                lease_expires_at=None,
                claim_token_hash_prefix=None,
            )
        claim_token_hash_prefix = _plain_hash_prefix(getattr(row, "claim_token_hash", None))
        guard_status = _payload_extraction_work_item_claim_guard(
            row,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            now=renewed_at,
        )
        if guard_status != "active":
            return _payload_extraction_work_item_renewal_response(
                row=row,
                renewal_result=guard_status,
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                renewed_at=renewed_at,
                lease_expires_at=getattr(row, "lease_expires_at", None),
                claim_token_hash_prefix=claim_token_hash_prefix,
            )
        previous_lease_expires_at = getattr(row, "lease_expires_at", None)
        row.lease_expires_at = next_lease_expires_at
        row.work_item_json = _payload_extraction_work_item_json_with_event(
            getattr(row, "work_item_json", None),
            event_name="last_renewal",
            event_metadata={
                "profile": "generated-site-crawler-payload-extraction-work-item-renewal-metadata-v1",
                "worker_id_hash_prefix": _stable_hash_prefix(normalized_worker_id),
                "renewed_at": renewed_at.isoformat(),
                "previous_lease_expires_at": _datetime_iso(previous_lease_expires_at),
                "lease_expires_at": next_lease_expires_at.isoformat(),
                "visibility_timeout_seconds": timeout_seconds,
                "claim_token_hash_prefix": claim_token_hash_prefix,
                "execution_policy": {
                    "renewal_only": True,
                    "payload_bytes_read": False,
                    "payload_written": False,
                    "raw_claim_token_persisted": False,
                },
            },
        )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        return _payload_extraction_work_item_renewal_response(
            row=row,
            renewal_result="renewed",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            renewed_at=renewed_at,
            lease_expires_at=next_lease_expires_at,
            claim_token_hash_prefix=claim_token_hash_prefix,
        )

    def payload_extraction_work_item_liveness_profile(
        self,
        db: Session,
        *,
        heartbeat_stale_after_seconds: int = 120,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(heartbeat_stale_after_seconds, bool) or heartbeat_stale_after_seconds < 1:
            raise ValueError("heartbeat_stale_after_seconds must be positive")
        bounded_limit = _bounded_payload_extraction_liveness_limit(limit)
        observed_at = now or datetime.now(UTC)
        rows = list(
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.status == "claimed")
            .order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkItem.lease_expires_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkItem.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_rows = rows[:bounded_limit]
        liveness_status_counts = {
            "active_heartbeat": 0,
            "stale_heartbeat": 0,
            "missing_heartbeat": 0,
            "expired_lease": 0,
        }
        worker_claim_counts: dict[str, int] = {}
        heartbeat_stage_counts: dict[str, int] = {}
        claimed_profiles: list[dict[str, object]] = []
        latest_heartbeat_at: datetime | None = None
        for row in sampled_rows:
            worker_hash_prefix = _stable_hash_prefix(str(getattr(row, "claimed_by", "unknown") or "unknown"))
            worker_claim_counts[worker_hash_prefix] = worker_claim_counts.get(worker_hash_prefix, 0) + 1
            heartbeat = _payload_extraction_work_item_last_heartbeat(row)
            heartbeat_at = heartbeat.get("heartbeat_at") if isinstance(heartbeat, dict) else None
            worker_stage = heartbeat.get("worker_stage") if isinstance(heartbeat, dict) else None
            if isinstance(worker_stage, str) and worker_stage:
                heartbeat_stage_counts[worker_stage] = heartbeat_stage_counts.get(worker_stage, 0) + 1
            lease_expires_at = getattr(row, "lease_expires_at", None)
            heartbeat_age_seconds = (
                max(0, int((observed_at - heartbeat_at).total_seconds()))
                if isinstance(heartbeat_at, datetime)
                else None
            )
            if isinstance(lease_expires_at, datetime) and lease_expires_at <= observed_at:
                liveness_status = "expired_lease"
            elif heartbeat_age_seconds is None:
                liveness_status = "missing_heartbeat"
            elif heartbeat_age_seconds > heartbeat_stale_after_seconds:
                liveness_status = "stale_heartbeat"
            else:
                liveness_status = "active_heartbeat"
            liveness_status_counts[liveness_status] = liveness_status_counts.get(liveness_status, 0) + 1
            if isinstance(heartbeat_at, datetime) and (latest_heartbeat_at is None or heartbeat_at > latest_heartbeat_at):
                latest_heartbeat_at = heartbeat_at
            claimed_profiles.append(
                {
                    **_serialize_payload_extraction_work_item(row),
                    "worker_id_hash_prefix": worker_hash_prefix,
                    "liveness_status": liveness_status,
                    "worker_stage": worker_stage,
                    "heartbeat_at": _datetime_iso(heartbeat_at),
                    "heartbeat_age_seconds_bucket": _seconds_age_bucket(heartbeat_age_seconds),
                }
            )
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_LIVENESS_PROFILE,
            "source": "generated_site_crawler_payload_extraction_work_items",
            "observed_at": observed_at.isoformat(),
            "heartbeat_stale_after_seconds": heartbeat_stale_after_seconds,
            "claimed_work_item_scan_limit": bounded_limit,
            "claimed_work_item_scan_count": len(sampled_rows),
            "claimed_work_item_truncated": len(rows) > bounded_limit,
            "liveness_status_counts": dict(sorted(liveness_status_counts.items())),
            "worker_claim_counts": dict(sorted(worker_claim_counts.items())),
            "heartbeat_stage_counts": dict(sorted(heartbeat_stage_counts.items())),
            "latest_heartbeat_at": _datetime_iso(latest_heartbeat_at),
            "claimed_work_items": claimed_profiles,
            "execution_policy": {
                "metadata_only": True,
                "payload_bytes_read": False,
                "payload_written": False,
                "lease_renewal": False,
                "reclaim_execution": False,
                "raw_worker_identity_returned": False,
                "raw_claim_tokens_returned": False,
            },
            "limitations": [
                "metadata_only_payload_extraction_work_item_liveness_profile",
                "bounded_claimed_work_item_scan",
                "heartbeat_metadata_only",
                "not_worker_process_probe",
                "not_claim_renewal",
                "not_reclaim_execution",
                "not_payload_extractor",
                "not_payload_writer",
                "not_distributed_worker_cluster",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
                "raw_claim_tokens_not_returned",
                "raw_urls_not_returned",
                "source_payload_bytes_not_returned",
                "extracted_payload_body_not_returned",
            ],
        }

    def reclaim_expired_payload_extraction_work_items(
        self,
        db: Session,
        *,
        limit: int = 100,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_limit(limit)
        if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        reclaim_now = now or datetime.now(UTC)
        rows = list(
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.status == "claimed")
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.lease_expires_at <= reclaim_now)
            .order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkItem.lease_expires_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkItem.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_rows = rows[:bounded_limit]
        reclaimed_count = 0
        dead_lettered_count = 0
        reclaim_profiles: list[dict[str, object]] = []
        for row in sampled_rows:
            attempt_count = int(getattr(row, "attempt_count", 0) or 0)
            max_attempts = int(getattr(row, "max_attempts", 3) or 3)
            lease_expires_at = getattr(row, "lease_expires_at", None)
            expired_age_seconds = (
                max(0, int((reclaim_now - lease_expires_at).total_seconds()))
                if isinstance(lease_expires_at, datetime)
                else None
            )
            claim_hash_prefix = _plain_hash_prefix(getattr(row, "claim_token_hash", None))
            if attempt_count >= max_attempts:
                row.status = "failed"
                row.last_result_status = "lease_expired_dead_lettered"
                row.last_error_kind = "LeaseExpired"
                reclaim_result = "dead_lettered"
                dead_lettered_count += 1
            else:
                row.status = "pending"
                row.next_attempt_at = reclaim_now + timedelta(seconds=retry_delay_seconds)
                row.last_result_status = "lease_expired_reclaimed"
                row.last_error_kind = "LeaseExpired"
                reclaim_result = "reclaimed"
                reclaimed_count += 1
            row.claimed_by = None
            row.claim_token_hash = None
            row.lease_expires_at = None
            row.work_item_json = _payload_extraction_work_item_json(
                row,
                result_status=row.last_result_status,
                completion_summary={"reclaim_result": reclaim_result},
                worker_id=None,
                claim_token_hash_prefix=claim_hash_prefix,
                completed_at=reclaim_now,
            )
            reclaim_profiles.append(
                {
                    **_serialize_payload_extraction_work_item(row),
                    "expired_lease_age_seconds": expired_age_seconds,
                    "reclaim_result": reclaim_result,
                }
            )
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_RECLAIM_PROFILE,
            "source": "generated_site_crawler_payload_extraction_work_items",
            "as_of": reclaim_now.isoformat(),
            "sample_coverage": {
                "limit": bounded_limit,
                "expired_claim_sampled_count": len(sampled_rows),
                "expired_claim_sample_truncated": len(rows) > bounded_limit,
            },
            "reclaimed_work_item_count": reclaimed_count,
            "dead_lettered_work_item_count": dead_lettered_count,
            "reclaim_profiles": reclaim_profiles,
            "execution_policy": {
                "metadata_only": True,
                "bounded_expired_claim_reclaim": True,
                "payload_bytes_read": False,
                "payload_written": False,
                "raw_claim_tokens_returned": False,
            },
            "limitations": [
                "bounded_payload_extraction_work_item_expired_claim_reclaim",
                "metadata_only_expired_claim_scan",
                "payload_bytes_not_read",
                "not_payload_extractor",
                "not_payload_writer",
                "not_worker_process_probe",
                "not_distributed_worker_cluster",
                "not_exactly_once_worker_runtime",
                "raw_urls_not_returned",
                "source_payload_bytes_not_returned",
                "extracted_payload_body_not_returned",
                "raw_claim_tokens_not_returned",
            ],
        }

    def payload_extraction_worker_fleet_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        worker_group: str | None = None,
        heartbeat_stale_after_seconds: int = 120,
        target_ready_backlog_per_worker: int = 50,
        max_recommended_worker_count: int = 1000,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = _bounded_payload_extraction_liveness_limit(limit)
        normalized_worker_group = (
            _required_text(worker_group, field_name="worker_group", max_length=96)
            if worker_group is not None
            else None
        )
        if isinstance(heartbeat_stale_after_seconds, bool) or heartbeat_stale_after_seconds < 1:
            raise ValueError("heartbeat_stale_after_seconds must be positive")
        if (
            isinstance(target_ready_backlog_per_worker, bool)
            or not isinstance(target_ready_backlog_per_worker, int)
            or not 1 <= target_ready_backlog_per_worker <= 1_000_000
        ):
            raise ValueError("target_ready_backlog_per_worker must be between 1 and 1000000")
        if (
            isinstance(max_recommended_worker_count, bool)
            or not isinstance(max_recommended_worker_count, int)
            or not 1 <= max_recommended_worker_count <= 100_000
        ):
            raise ValueError("max_recommended_worker_count must be between 1 and 100000")
        profile_now = now or datetime.now(UTC)

        work_rows = list(
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .order_by(
                GeneratedSiteCrawlerPayloadExtractionWorkItem.next_attempt_at.asc(),
                GeneratedSiteCrawlerPayloadExtractionWorkItem.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sampled_work_rows = work_rows[:bounded_limit]
        pending_due_count = 0
        pending_delayed_count = 0
        retry_pending_count = 0
        claimed_active_count = 0
        claimed_expired_count = 0
        work_item_status_counts: dict[str, int] = {}
        work_item_result_counts: dict[str, int] = {}
        worker_samples_by_hash: dict[str, dict[str, object]] = {}
        heartbeat_status_counts = {
            "active_heartbeat": 0,
            "stale_heartbeat": 0,
            "missing_heartbeat": 0,
            "expired_lease": 0,
        }
        for row in sampled_work_rows:
            status = str(getattr(row, "status", None) or "unknown")
            work_item_status_counts[status] = work_item_status_counts.get(status, 0) + 1
            result_status = getattr(row, "last_result_status", None)
            if isinstance(result_status, str) and result_status:
                work_item_result_counts[result_status] = work_item_result_counts.get(result_status, 0) + 1
            next_attempt_at = getattr(row, "next_attempt_at", None)
            lease_expires_at = getattr(row, "lease_expires_at", None)
            if status == "pending":
                if isinstance(next_attempt_at, datetime) and next_attempt_at > profile_now:
                    pending_delayed_count += 1
                    if result_status:
                        retry_pending_count += 1
                else:
                    pending_due_count += 1
            elif status == "claimed":
                if isinstance(lease_expires_at, datetime) and lease_expires_at <= profile_now:
                    claimed_expired_count += 1
                    liveness_status = "expired_lease"
                else:
                    claimed_active_count += 1
                    heartbeat = _payload_extraction_work_item_last_heartbeat(row)
                    heartbeat_at = heartbeat.get("heartbeat_at") if isinstance(heartbeat, dict) else None
                    heartbeat_age_seconds = (
                        max(0, int((profile_now - heartbeat_at).total_seconds()))
                        if isinstance(heartbeat_at, datetime)
                        else None
                    )
                    if heartbeat_age_seconds is None:
                        liveness_status = "missing_heartbeat"
                    elif heartbeat_age_seconds > heartbeat_stale_after_seconds:
                        liveness_status = "stale_heartbeat"
                    else:
                        liveness_status = "active_heartbeat"
                heartbeat_status_counts[liveness_status] = heartbeat_status_counts.get(liveness_status, 0) + 1
                worker_hash = _stable_hash_prefix(str(getattr(row, "claimed_by", "unknown") or "unknown"))
                sample = worker_samples_by_hash.setdefault(
                    worker_hash,
                    _payload_extraction_worker_fleet_sample(worker_hash),
                )
                sample["claimed_work_item_count"] = int(sample["claimed_work_item_count"]) + 1
                sample[f"{liveness_status}_count"] = int(sample.get(f"{liveness_status}_count", 0) or 0) + 1
                sources = sample["worker_observation_sources"]
                if isinstance(sources, list) and "payload_extraction_work_item_liveness" not in sources:
                    sources.append("payload_extraction_work_item_liveness")

        lease_profile = self.payload_extraction_worker_lease_liveness_profile(
            db,
            limit=bounded_limit,
            worker_group=normalized_worker_group,
            now=profile_now,
        )
        lease_profiles = lease_profile.get("lease_profiles")
        if not isinstance(lease_profiles, list):
            lease_profiles = []
        for lease in lease_profiles:
            if not isinstance(lease, dict):
                continue
            worker_hash = str(lease.get("worker_id_hash_prefix") or "")
            if not worker_hash:
                continue
            sample = worker_samples_by_hash.setdefault(worker_hash, _payload_extraction_worker_fleet_sample(worker_hash))
            sample["worker_lease_profile_observed"] = True
            sample["worker_lease_liveness"] = lease.get("liveness")
            sample["worker_lease_status"] = lease.get("status")
            sample["worker_group"] = lease.get("worker_group")
            sample["lease_generation"] = lease.get("lease_generation")
            sample["seconds_until_expiry"] = lease.get("seconds_until_expiry")
            sources = sample["worker_observation_sources"]
            if isinstance(sources, list) and "payload_extraction_worker_lease_liveness" not in sources:
                sources.append("payload_extraction_worker_lease_liveness")

        worker_samples = list(worker_samples_by_hash.values())
        worker_samples.sort(key=lambda sample: str(sample.get("worker_id_hash_prefix") or ""))
        healthy_worker_count = 0
        degraded_worker_count = 0
        active_worker_count = 0
        worker_lease_observed_worker_count = 0
        worker_lease_active_worker_count = 0
        worker_lease_expiring_soon_worker_count = 0
        worker_lease_expired_active_worker_count = 0
        for sample in worker_samples:
            lease_liveness = str(sample.get("worker_lease_liveness") or "")
            if bool(sample.get("worker_lease_profile_observed")):
                worker_lease_observed_worker_count += 1
            if lease_liveness == "active":
                worker_lease_active_worker_count += 1
            elif lease_liveness == "expiring_soon":
                worker_lease_expiring_soon_worker_count += 1
            elif lease_liveness == "expired_active":
                worker_lease_expired_active_worker_count += 1
            has_active_capacity = lease_liveness in {"active", "expiring_soon"}
            if has_active_capacity:
                active_worker_count += 1
            worker_state = "healthy"
            if not has_active_capacity:
                worker_state = "degraded"
            if int(sample.get("expired_lease_count", 0) or 0) > 0:
                worker_state = "degraded"
            if int(sample.get("stale_heartbeat_count", 0) or 0) > 0:
                worker_state = "degraded"
            if int(sample.get("missing_heartbeat_count", 0) or 0) > 0:
                worker_state = "degraded"
            if int(sample.get("claimed_work_item_count", 0) or 0) > 0 and not has_active_capacity:
                worker_state = "degraded"
            sample["worker_state"] = worker_state
            if worker_state == "healthy":
                healthy_worker_count += 1
            else:
                degraded_worker_count += 1

        ready_backlog_count = pending_due_count + claimed_expired_count
        observed_workload_count = ready_backlog_count + claimed_active_count
        recommended_worker_count = 0
        if observed_workload_count > 0:
            recommended_worker_count = min(
                max_recommended_worker_count,
                max(1, math.ceil(observed_workload_count / target_ready_backlog_per_worker)),
            )
        worker_gap_count = max(0, recommended_worker_count - healthy_worker_count)
        sample_truncated = len(work_rows) > bounded_limit or bool(
            (lease_profile.get("sample_coverage") or {}).get("worker_lease_sample_truncated")
            if isinstance(lease_profile.get("sample_coverage"), dict)
            else False
        )

        readiness_reasons: list[str] = []
        if ready_backlog_count > 0 and healthy_worker_count == 0:
            readiness_status = "critical"
            readiness_reasons.append("ready_backlog_without_healthy_payload_workers")
        elif worker_gap_count > 0:
            readiness_status = "warning"
            readiness_reasons.append("healthy_payload_worker_count_below_recommended_count")
        else:
            readiness_status = "ok"
        if degraded_worker_count > 0:
            readiness_reasons.append("degraded_payload_workers_observed")
            if readiness_status == "ok":
                readiness_status = "warning"
        if claimed_expired_count > 0:
            readiness_reasons.append("expired_payload_work_item_claims_observed")
            if readiness_status == "ok":
                readiness_status = "warning"
        if sample_truncated:
            readiness_reasons.append("bounded_sample_truncated")
            if readiness_status == "ok":
                readiness_status = "warning"
        if not readiness_reasons:
            readiness_reasons.append("payload_worker_fleet_matches_observed_queue_pressure")

        if readiness_status == "critical":
            recommended_action = "start_generated_payload_extraction_workers"
        elif worker_gap_count > 0:
            recommended_action = "scale_generated_payload_extraction_workers"
        elif degraded_worker_count > 0 or claimed_expired_count > 0:
            recommended_action = "inspect_or_reclaim_generated_payload_extraction_workers"
        else:
            recommended_action = "no_payload_worker_fleet_change"

        return {
            "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORKER_FLEET_PROFILE,
            "source": "generated_site_crawler_payload_extraction_work_items",
            "as_of": profile_now.isoformat(),
            "worker_group_filter": normalized_worker_group,
            "readiness_status": readiness_status,
            "readiness_reasons": readiness_reasons,
            "fleet_summary": {
                "observed_worker_count": len(worker_samples),
                "active_worker_count": active_worker_count,
                "healthy_worker_count": healthy_worker_count,
                "degraded_worker_count": degraded_worker_count,
                "worker_lease_observed_worker_count": worker_lease_observed_worker_count,
                "worker_lease_active_worker_count": worker_lease_active_worker_count,
                "worker_lease_expiring_soon_worker_count": worker_lease_expiring_soon_worker_count,
                "worker_lease_expired_active_worker_count": worker_lease_expired_active_worker_count,
                "pending_due_count": pending_due_count,
                "pending_delayed_count": pending_delayed_count,
                "retry_pending_count": retry_pending_count,
                "claimed_active_count": claimed_active_count,
                "claimed_expired_count": claimed_expired_count,
                "ready_backlog_count": ready_backlog_count,
                "observed_workload_count": observed_workload_count,
                "target_ready_backlog_per_worker": target_ready_backlog_per_worker,
                "recommended_worker_count": recommended_worker_count,
                "worker_gap_count": worker_gap_count,
                "max_recommended_worker_count": max_recommended_worker_count,
                "sample_truncated": sample_truncated,
            },
            "scaling_recommendation": {
                "recommended_action": recommended_action,
                "recommended_worker_count": recommended_worker_count,
                "healthy_worker_count": healthy_worker_count,
                "worker_gap_count": worker_gap_count,
                "scale_basis": "observed_payload_workload_count_per_target_ready_backlog_per_worker",
            },
            "sample_coverage": {
                "limit": bounded_limit,
                "work_item_sampled_count": len(sampled_work_rows),
                "work_item_sample_truncated": len(work_rows) > bounded_limit,
                "worker_lease_sample_coverage": lease_profile.get("sample_coverage"),
            },
            "work_item_status_counts": dict(sorted(work_item_status_counts.items())),
            "work_item_result_counts": dict(sorted(work_item_result_counts.items())),
            "heartbeat_status_counts": dict(sorted(heartbeat_status_counts.items())),
            "worker_lease_liveness_counts": lease_profile.get("liveness_counts"),
            "worker_lease_status_counts": lease_profile.get("status_counts"),
            "worker_samples": worker_samples,
            "execution_policy": {
                "metadata_only": True,
                "bounded_worker_fleet_sample": True,
                "derived_from_payload_extraction_work_item_metadata": True,
                "derived_from_worker_lease_liveness_profile": True,
                "payload_bytes_read": False,
                "payload_written": False,
                "queue_mutation": False,
                "worker_process_probe": False,
                "worker_ids_returned": False,
                "worker_ids_hash_only_returned": True,
                "raw_urls_returned": False,
                "raw_claim_tokens_returned": False,
            },
            "limitations": [
                "generated_site_crawler_payload_extraction_worker_fleet_profile",
                "bounded_generated_payload_extraction_worker_fleet_profile",
                "metadata_only_worker_fleet_profile",
                "derived_from_payload_extraction_work_item_metadata",
                "derived_from_payload_extraction_worker_lease_liveness_profile",
                "payload_extraction_worker_lease_liveness_only",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_background_heartbeat_loop",
                "not_autoscaler",
                "not_payload_extractor",
                "not_payload_writer",
                "not_distributed_worker_cluster",
                "not_exactly_once_worker_runtime",
                "raw_worker_ids_not_returned",
                "raw_claim_tokens_not_returned",
                "raw_urls_not_returned",
                "source_payload_bytes_not_returned",
                "extracted_payload_body_not_returned",
            ],
        }

    def process_claimed_payload_extraction_work_item(
        self,
        db: Session,
        *,
        work_item_id: int,
        worker_id: str,
        claim_token: str,
        max_source_bytes: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES,
        max_text_chars: int = DEFAULT_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS,
        apply: bool = False,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
        normalized_worker_id = _required_text(worker_id, field_name="worker_id", max_length=255)
        normalized_claim_token = _required_text(claim_token, field_name="claim_token", max_length=512)
        source_byte_limit = _bounded_frontier_payload_extraction_source_bytes(max_source_bytes)
        text_char_limit = _bounded_frontier_payload_extraction_text_chars(max_text_chars)
        if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        process_now = now or datetime.now(UTC)
        row = (
            db.query(GeneratedSiteCrawlerPayloadExtractionWorkItem)
            .filter(GeneratedSiteCrawlerPayloadExtractionWorkItem.id == normalized_work_item_id)
            .with_for_update()
            .one_or_none()
        )
        if row is None:
            return _payload_extraction_work_item_process_response(
                row=None,
                process_result="not_found",
                worker_id=normalized_worker_id,
                processed_at=process_now,
                extraction_result=None,
                completion=None,
            )
        guard_status = _payload_extraction_work_item_claim_guard(
            row,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            now=process_now,
        )
        if guard_status != "active":
            return _payload_extraction_work_item_process_response(
                row=row,
                process_result=guard_status,
                worker_id=normalized_worker_id,
                processed_at=process_now,
                extraction_result=None,
                completion=None,
            )
        self.heartbeat_payload_extraction_work_item(
            db,
            work_item_id=normalized_work_item_id,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            worker_stage="extracting",
            progress_summary={"phase": "extracting", "apply": apply},
            now=process_now,
        )
        candidate = _payload_extraction_work_item_candidate(row)
        try:
            extraction_result = _frontier_payload_extraction_write_candidate_result(
                self,
                db,
                crawler_id=_required_positive_int(getattr(row, "site_crawler_id", None), field_name="site_crawler_id"),
                selected_candidate=candidate,
                source_byte_limit=source_byte_limit,
                text_char_limit=text_char_limit,
                apply=apply,
                work_item_execution=True,
            )
        except Exception as exc:
            completion = self.complete_payload_extraction_work_item(
                db,
                work_item_id=normalized_work_item_id,
                worker_id=normalized_worker_id,
                claim_token=normalized_claim_token,
                completion_status="retry",
                completion_summary={
                    "result_status": "extraction_exception",
                    "error_kind": type(exc).__name__[:120],
                    "payload_written": False,
                    "payload_bytes_read": False,
                },
                retry_delay_seconds=retry_delay_seconds,
                now=process_now,
            )
            return _payload_extraction_work_item_process_response(
                row=row,
                process_result="retry",
                worker_id=normalized_worker_id,
                processed_at=process_now,
                extraction_result=None,
                completion=completion,
                error_kind=type(exc).__name__[:120],
            )
        execution_status = str(extraction_result.get("execution_status") or "unknown")
        if execution_status in {"payload_writer_called", "dry_run_ready"}:
            completion_status = "completed"
            result_status = execution_status
        elif execution_status.startswith("blocked_"):
            completion_status = "retry"
            result_status = execution_status
        else:
            completion_status = "retry"
            result_status = execution_status
        writer_result = extraction_result.get("payload_writer_result")
        completion = self.complete_payload_extraction_work_item(
            db,
            work_item_id=normalized_work_item_id,
            worker_id=normalized_worker_id,
            claim_token=normalized_claim_token,
            completion_status=completion_status,
            completion_summary={
                "result_status": result_status,
                "payload_storage_decision": (
                    writer_result.get("storage_decision") if isinstance(writer_result, dict) else None
                ),
                "payload_id": writer_result.get("id") if isinstance(writer_result, dict) else None,
                "payload_written": extraction_result.get("payload_written") is True,
                "payload_bytes_read": extraction_result.get("payload_bytes_read") is True,
                "source_capture_kind": getattr(row, "source_capture_kind", None),
                "source_capture_id": getattr(row, "source_capture_id", None),
            },
            retry_delay_seconds=retry_delay_seconds,
            now=process_now,
        )
        process_result = str(completion.get("completion_result") if isinstance(completion, dict) else completion_status)
        return _payload_extraction_work_item_process_response(
            row=row,
            process_result=process_result,
            worker_id=normalized_worker_id,
            processed_at=process_now,
            extraction_result=extraction_result,
            completion=completion,
        )

    def record_due_schedule_requests(
        self,
        db: Session,
        *,
        limit: int = 20,
        now: datetime | None = None,
    ) -> dict[str, object]:
        request_limit = _bounded_limit(limit)
        current_time = now or datetime.now(UTC)
        due_rows = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.status == "active")
            .filter(GeneratedSiteCrawler.schedule_status == "active")
            .filter(GeneratedSiteCrawler.review_status == "approved")
            .filter(GeneratedSiteCrawler.next_due_at.isnot(None))
            .filter(GeneratedSiteCrawler.next_due_at <= current_time)
            .order_by(GeneratedSiteCrawler.next_due_at.asc(), GeneratedSiteCrawler.id.asc())
            .limit(request_limit + 1)
            .all()
        )
        due_crawlers = due_rows[:request_limit]
        request_status_counts: dict[str, int] = {}
        request_summaries: list[dict[str, object]] = []
        inserted_request_count = 0
        already_recorded_request_count = 0
        blocked_crawler_count = 0

        for crawler in due_crawlers:
            _required_positive_int(getattr(crawler, "id", None), field_name="crawler_id")
            script_id = _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id")
            latest_run_id = getattr(crawler, "latest_run_id", None)
            run_key = _site_crawler_schedule_run_key(crawler)
            blockers = _site_crawler_schedule_blockers(crawler)
            if blockers:
                request_status = "blocked"
                blocked_crawler_count += 1
                row = None
            else:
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
                        latest_run_id=_optional_positive_int(latest_run_id, field_name="latest_run_id"),
                        automation_kind="schedule",
                        automation_status="site_crawler_schedule_due",
                        deployment_status=_optional_text(
                            getattr(crawler, "deployment_status", None),
                            field_name="deployment_status",
                            max_length=64,
                        )
                        or "unknown",
                        trigger="generated_site_crawler_next_due_at",
                        request_status="pending",
                        request_json=_site_crawler_schedule_request_json(
                            crawler=crawler,
                            run_key=run_key,
                            requested_at=current_time,
                        ),
                    )
                    db.add(row)
                    flush = getattr(db, "flush", None)
                    if callable(flush):
                        flush()
            request_status_counts[request_status] = request_status_counts.get(request_status, 0) + 1
            request_summaries.append(
                _serialize_site_crawler_schedule_request(
                    crawler=crawler,
                    request=row,
                    request_status=request_status,
                    blockers=blockers,
                )
            )

        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        return {
            "profile": GENERATED_SITE_CRAWLER_SCHEDULE_REQUEST_LEDGER_PROFILE,
            "source": "generated_site_crawlers_and_generated_crawler_automation_requests",
            "request_limit": request_limit,
            "due_crawler_count": len(due_crawlers),
            "due_crawler_truncated": len(due_rows) > request_limit,
            "inserted_request_count": inserted_request_count,
            "already_recorded_request_count": already_recorded_request_count,
            "blocked_crawler_count": blocked_crawler_count,
            "request_status_counts": dict(sorted(request_status_counts.items())),
            "schedule_request_policy": {
                "profile": "generated-site-crawler-manual-schedule-request-policy-v1",
                "due_selection": "active_approved_active_schedule_next_due_at_lte_now",
                "run_key_scope": "site_crawler_id_script_id_latest_run_id_next_due_at",
                "requires_latest_generated_run": True,
                "creates_automation_requests": True,
                "launches_crawlers": False,
                "advances_next_due_at": False,
            },
            "requests": request_summaries,
            "limitations": [
                "manual_due_window_enqueue_only",
                "bounded_due_scan",
                "request_ledger_only",
                "not_schedule_daemon",
                "not_crawler_execution",
                "not_worker_claim",
                "not_cursor_advancement",
                "not_next_due_calculation",
                "not_atomic_database_upsert",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def schedule_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_worker_id(worker_id)
        timeout_seconds = _bounded_visibility_timeout_seconds(visibility_timeout_seconds)
        tick_at = _normalize_datetime(now or datetime.now(UTC))
        claim_expires_at = tick_at + timedelta(seconds=timeout_seconds)

        query = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.request_status == "pending")
            .filter(GeneratedCrawlerAutomationRequest.automation_kind == "schedule")
            .filter(GeneratedCrawlerAutomationRequest.automation_status == "site_crawler_schedule_due")
            .order_by(
                GeneratedCrawlerAutomationRequest.requested_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
        )
        with_for_update = getattr(query, "with_for_update", None)
        if callable(with_for_update):
            try:
                query = with_for_update(skip_locked=True)
            except TypeError:
                query = with_for_update()
        sampled_rows = query.limit(1).all()
        skipped_request_profiles: list[dict[str, object]] = []
        request = sampled_rows[0] if sampled_rows else None

        if request is None:
            return _schedule_worker_tick_response(
                request=None,
                crawler=None,
                run=None,
                tick_result="no_pending_site_crawler_schedule_request",
                worker_id=normalized_worker_id,
                visibility_timeout_seconds=timeout_seconds,
                claimed_at=tick_at,
                claim_expires_at=claim_expires_at,
                claim_token=None,
                claim_token_hash_prefix=None,
                blockers=[],
                skipped_request_profiles=skipped_request_profiles,
            )

        crawler = None
        run = None
        crawler_id = _schedule_request_crawler_id(request)
        if crawler_id is not None:
            crawler_query = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id)
            with_for_update = getattr(crawler_query, "with_for_update", None)
            if callable(with_for_update):
                crawler_query = with_for_update()
            crawler = crawler_query.one_or_none()

        latest_run_id = (
            _optional_int_or_none(getattr(crawler, "latest_run_id", None))
            if crawler is not None
            else _optional_int_or_none(getattr(request, "latest_run_id", None))
        )
        if latest_run_id is not None:
            try:
                run = db.query(GeneratedScriptRun).filter(GeneratedScriptRun.id == latest_run_id).one_or_none()
            except Exception:
                run = None
        blockers = _site_crawler_schedule_worker_blockers(request=request, crawler=crawler, run=run)
        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        claim_token_hash_prefix = claim_token_hash[:16]
        claim_count = _non_negative_int(getattr(request, "claim_count", None)) + 1
        request.request_status = "claimed"
        request.claimed_by_worker = normalized_worker_id
        request.claimed_at = tick_at
        request.claim_expires_at = claim_expires_at
        request.claim_token_hash = claim_token_hash
        request.claim_token_hash_prefix = claim_token_hash_prefix
        request.claim_count = claim_count
        request.claim_json = {
            "profile": "generated-site-crawler-schedule-worker-tick-claim-metadata-v1",
            "worker_id": normalized_worker_id,
            "claimed_at": tick_at.isoformat(),
            "claim_expires_at": claim_expires_at.isoformat(),
            "visibility_timeout_seconds": timeout_seconds,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "claim_count": claim_count,
            "site_crawler_id": crawler_id,
            "plan_status": "blocked" if blockers else "ready",
            "blockers": blockers,
            "execution_policy": {
                "launch_crawler": False,
                "completes_request": False,
                "advances_cursor": False,
                "writes_payload": False,
            },
        }
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()

        return _schedule_worker_tick_response(
            request=request,
            crawler=crawler,
            run=run,
            tick_result="claimed",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=timeout_seconds,
            claimed_at=tick_at,
            claim_expires_at=claim_expires_at,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash_prefix,
            blockers=blockers,
            skipped_request_profiles=skipped_request_profiles,
        )

    def record_useful_payload(
        self,
        db: Session,
        *,
        crawler_id: int,
        generated_run_id: int,
        payload: bytes,
        content_type: str,
        idempotency_key: str | None = None,
        source_capture_kind: str | None = None,
        source_capture_id: int | None = None,
        template_noise_ratio: float | None = None,
        source_response_digest: str | None = None,
        schema_version: str | None = None,
        selector_version: str | None = None,
        provenance: dict[str, Any] | None = None,
        storage_skip_decision: bool = False,
        storage_skip_reason: str | None = None,
    ) -> dict[str, object]:
        site_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        run_id = _required_positive_int(generated_run_id, field_name="generated_run_id")
        crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == site_crawler_id).one_or_none()
        if crawler is None:
            raise LookupError("generated site crawler not found")
        storage_policy = _validated_useful_payload_storage_policy(getattr(crawler, "storage_policy_json", None))
        blockers = _useful_payload_write_blockers(crawler, run_id=run_id)
        if blockers:
            raise ValueError(", ".join(blockers))

        payload_bytes = _required_payload_bytes(payload)
        payload_digest = f"sha256:{hashlib.sha256(payload_bytes).hexdigest()}"
        payload_size_bytes = len(payload_bytes)
        normalized_content_type = _required_text(content_type, field_name="content_type", max_length=120)
        normalized_capture_kind = _optional_capture_kind(source_capture_kind)
        normalized_capture_id = _optional_positive_int(source_capture_id, field_name="source_capture_id")
        normalized_template_noise_ratio = _optional_ratio(
            template_noise_ratio,
            field_name="template_noise_ratio",
        )
        normalized_source_response_digest = _optional_sha256_digest(
            source_response_digest,
            field_name="source_response_digest",
        )
        normalized_schema_version = _optional_text(schema_version, field_name="schema_version", max_length=64)
        normalized_selector_version = _optional_text(selector_version, field_name="selector_version", max_length=64)
        normalized_provenance = _normalize_payload_provenance(provenance)
        normalized_skip_reason = _optional_low_cardinality_token(
            storage_skip_reason,
            field_name="storage_skip_reason",
            max_length=120,
        )
        normalized_idempotency_key = _payload_idempotency_key(
            provided=idempotency_key,
            crawler_id=site_crawler_id,
            generated_run_id=run_id,
            source_capture_kind=normalized_capture_kind,
            source_capture_id=normalized_capture_id,
            payload_digest=payload_digest,
        )
        existing = (
            db.query(GeneratedSiteCrawlerPayload)
            .filter(GeneratedSiteCrawlerPayload.idempotency_key == normalized_idempotency_key)
            .one_or_none()
        )
        if existing is not None:
            return serialize_generated_site_crawler_payload(
                existing,
                idempotency_status="already_recorded",
                storage_policy=storage_policy,
            )
        content_signature = _payload_content_signature(
            payload_bytes=payload_bytes,
            content_type=normalized_content_type,
        )

        storage_decision, decision_reason = _payload_storage_decision(
            storage_policy=storage_policy,
            payload_size_bytes=payload_size_bytes,
            template_noise_ratio=normalized_template_noise_ratio,
            storage_skip_decision=storage_skip_decision,
            storage_skip_reason=normalized_skip_reason,
        )
        schema_selector_rejection_reason = _payload_schema_selector_rejection_reason(
            storage_policy=storage_policy,
            crawler=crawler,
            schema_version=normalized_schema_version,
            selector_version=normalized_selector_version,
        )
        if storage_decision == "stored" and schema_selector_rejection_reason is not None:
            storage_decision = "rejected"
            decision_reason = schema_selector_rejection_reason
        duplicate_payload = None
        near_duplicate_decision = "not_checked"
        if storage_decision == "stored":
            if storage_policy.get("cross_crawler_exact_signature_skip_enabled") is True:
                duplicate_payload = _existing_stored_payload_with_signature(
                    db,
                    site_crawler_id=None,
                    content_signature=content_signature,
                )
                if duplicate_payload is not None:
                    storage_decision = "skipped"
                    if getattr(duplicate_payload, "site_crawler_id", None) == site_crawler_id:
                        decision_reason = "near_duplicate_signature_match"
                        near_duplicate_decision = "skipped_exact_signature_match"
                    else:
                        decision_reason = "cross_crawler_signature_match"
                        near_duplicate_decision = "skipped_cross_crawler_signature"
                else:
                    near_duplicate_decision = "unique_global_signature"
            elif storage_policy.get("near_duplicate_skip_enabled") is True:
                duplicate_payload = _existing_stored_payload_with_signature(
                    db,
                    site_crawler_id=site_crawler_id,
                    content_signature=content_signature,
                )
                if duplicate_payload is not None:
                    storage_decision = "skipped"
                    decision_reason = "near_duplicate_signature_match"
                    near_duplicate_decision = "skipped_exact_signature_match"
                else:
                    near_duplicate_decision = "unique_signature"
            else:
                near_duplicate_decision = "signature_recorded_only"
        if (
            storage_decision == "stored"
            and duplicate_payload is None
            and normalized_capture_kind is not None
            and normalized_capture_id is not None
        ):
            duplicate_payload = _existing_stored_primary_payload_for_source_capture(
                db,
                site_crawler_id=site_crawler_id,
                source_capture_kind=normalized_capture_kind,
                source_capture_id=normalized_capture_id,
            )
            if duplicate_payload is not None:
                storage_decision = "skipped"
                decision_reason = "source_capture_primary_payload_exists"
                near_duplicate_decision = "skipped_source_capture_primary"
        if (
            storage_decision == "stored"
            and duplicate_payload is None
            and storage_policy.get("similarity_storage_skip_enabled") is True
        ):
            similarity_match = _existing_similar_payload_for_write(
                db,
                site_crawler_id=site_crawler_id,
                payload_bytes=payload_bytes,
                content_type=normalized_content_type,
                storage_policy=storage_policy,
            )
            if similarity_match is not None:
                duplicate_payload, similarity_evidence = similarity_match
                storage_decision = "skipped"
                if getattr(duplicate_payload, "site_crawler_id", None) == site_crawler_id:
                    decision_reason = "verified_similarity_match"
                    near_duplicate_decision = "skipped_verified_similarity"
                else:
                    decision_reason = "cross_crawler_similarity_match"
                    near_duplicate_decision = "skipped_cross_crawler_similarity"
                normalized_provenance = {
                    **(normalized_provenance or {}),
                    "similarity_storage_gate": similarity_evidence,
                }
        if (
            storage_decision == "stored"
            and duplicate_payload is None
            and storage_policy.get("field_similarity_storage_skip_enabled") is True
        ):
            field_similarity_match = _existing_field_similar_payload_for_write(
                db,
                site_crawler_id=site_crawler_id,
                normalized_provenance=normalized_provenance,
                storage_policy=storage_policy,
            )
            if field_similarity_match is not None:
                duplicate_payload, field_similarity_evidence = field_similarity_match
                storage_decision = "skipped"
                if getattr(duplicate_payload, "site_crawler_id", None) == site_crawler_id:
                    decision_reason = "field_similarity_match"
                    near_duplicate_decision = "skipped_field_similarity"
                else:
                    decision_reason = "cross_crawler_field_similarity_match"
                    near_duplicate_decision = "skipped_cross_crawler_field_similarity"
                normalized_provenance = {
                    **(normalized_provenance or {}),
                    "field_similarity_storage_gate": field_similarity_evidence,
                }
        if storage_decision == "skipped" and near_duplicate_decision == "not_checked":
            near_duplicate_decision = "not_checked_skipped_by_policy"
        elif storage_decision != "stored" and near_duplicate_decision == "not_checked":
            near_duplicate_decision = "not_checked_rejected_by_policy"
        payload_storage_key: str | None = None
        stored_payload_digest = payload_digest
        stored_payload_size_bytes = payload_size_bytes
        if storage_decision == "stored":
            storage_key = _generated_useful_payload_key(
                crawler_id=site_crawler_id,
                payload_digest=payload_digest,
                content_type=normalized_content_type,
            )
            stored = build_artifact_storage().put_bytes(
                storage_key,
                payload_bytes,
                content_type=normalized_content_type,
            )
            payload_storage_key = str(getattr(stored, "storage_key", storage_key) or storage_key)
            stored_hash = str(getattr(stored, "content_hash", "") or "").strip().lower()
            if stored_hash:
                stored_payload_digest = _normalize_sha256_digest(stored_hash)
            stored_size = getattr(stored, "size_bytes", None)
            if isinstance(stored_size, int) and stored_size >= 0:
                stored_payload_size_bytes = stored_size

        row = GeneratedSiteCrawlerPayload(
            site_crawler_id=site_crawler_id,
            generated_run_id=run_id,
            script_id=_required_positive_int(getattr(crawler, "script_id", None), field_name="script_id"),
            source_capture_kind=normalized_capture_kind,
            source_capture_id=normalized_capture_id,
            idempotency_key=normalized_idempotency_key,
            payload_storage_key=payload_storage_key,
            payload_digest=stored_payload_digest,
            payload_size_bytes=stored_payload_size_bytes,
            payload_content_type=normalized_content_type,
            payload_kind=str(storage_policy["payload_kind"]),
            payload_role="primary",
            payload_storage_backend=str(storage_policy["payload_storage_backend"]),
            payload_hash_algorithm=str(storage_policy["payload_hash_algorithm"]),
            content_signature_algorithm=CONTENT_SIGNATURE_ALGORITHM,
            content_signature=content_signature,
            duplicate_of_payload_id=(
                _optional_positive_int(getattr(duplicate_payload, "id", None), field_name="duplicate_of_payload_id")
                if duplicate_payload is not None
                else None
            ),
            near_duplicate_decision=near_duplicate_decision,
            storage_decision=storage_decision,
            decision_reason=decision_reason,
            template_noise_ratio=normalized_template_noise_ratio,
            source_response_digest=normalized_source_response_digest,
            schema_version=normalized_schema_version,
            selector_version=normalized_selector_version,
            storage_policy_json=_compact_payload_storage_policy(storage_policy),
            provenance_json=normalized_provenance,
        )
        db.add(row)
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
        lsh_band_count = 0
        if storage_decision == "stored" and storage_policy.get("minhash_lsh_index_enabled") is True:
            lsh_band_count = _record_payload_lsh_bands(
                db,
                row=row,
                payload_bytes=payload_bytes,
                content_type=normalized_content_type,
                storage_policy=storage_policy,
            )
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            refresh(row)
        return serialize_generated_site_crawler_payload(
            row,
            idempotency_status="inserted",
            storage_policy=storage_policy,
            lsh_band_count=lsh_band_count,
        )

    def advance_schedule_cursor_from_request(
        self,
        db: Session,
        *,
        request_id: int,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_request_id = _required_positive_int(request_id, field_name="request_id")
        advanced_at = _normalize_datetime(now or datetime.now(UTC))
        request_query = db.query(GeneratedCrawlerAutomationRequest).filter(
            GeneratedCrawlerAutomationRequest.id == normalized_request_id
        )
        with_for_update = getattr(request_query, "with_for_update", None)
        if callable(with_for_update):
            request_query = with_for_update()
        request = request_query.one_or_none()
        if request is None:
            raise LookupError("generated site crawler schedule request not found")

        crawler_id = _schedule_request_crawler_id(request)
        if crawler_id is None:
            return _schedule_cursor_advancement_response(
                crawler=None,
                request=request,
                advancement_status="blocked",
                advanced_at=advanced_at,
                completion_status=_schedule_request_completion_status(request),
                previous_next_due_at=None,
                next_due_at=None,
                blockers=["missing_site_crawler_id"],
                cursor_policy=_schedule_cursor_policy(None, None),
            )

        crawler_query = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id)
        with_for_update = getattr(crawler_query, "with_for_update", None)
        if callable(with_for_update):
            crawler_query = with_for_update()
        crawler = crawler_query.one_or_none()
        if crawler is None:
            raise LookupError("generated site crawler not found")

        existing_advancement = _schedule_cursor_advancement_metadata(request)
        if existing_advancement is not None:
            return _schedule_cursor_advancement_response(
                crawler=crawler,
                request=request,
                advancement_status="already_advanced",
                advanced_at=advanced_at,
                completion_status=_schedule_request_completion_status(request),
                previous_next_due_at=_parse_iso_datetime(existing_advancement.get("previous_next_due_at")),
                next_due_at=_parse_iso_datetime(existing_advancement.get("next_due_at")),
                blockers=[],
                cursor_policy=_schedule_cursor_policy(
                    getattr(crawler, "schedule_json", None),
                    existing_advancement.get("completion_status"),
                ),
            )

        completion_status = _schedule_request_completion_status(request)
        previous_next_due_at = _schedule_request_due_at(request) or getattr(crawler, "next_due_at", None)
        previous_next_due_at = _normalize_datetime(previous_next_due_at) if previous_next_due_at is not None else None
        blockers = _schedule_cursor_advancement_blockers(
            crawler=crawler,
            request=request,
            completion_status=completion_status,
            previous_next_due_at=previous_next_due_at,
        )
        if blockers:
            return _schedule_cursor_advancement_response(
                crawler=crawler,
                request=request,
                advancement_status="blocked",
                advanced_at=advanced_at,
                completion_status=completion_status,
                previous_next_due_at=previous_next_due_at,
                next_due_at=getattr(crawler, "next_due_at", None),
                blockers=blockers,
                cursor_policy=_schedule_cursor_policy(getattr(crawler, "schedule_json", None), completion_status),
            )

        assert completion_status is not None
        assert previous_next_due_at is not None
        completed_at = _normalize_datetime(getattr(request, "completed_at", None) or advanced_at)
        cursor_watermark_at = max(completed_at, advanced_at)
        next_due_at = _next_due_at_for_schedule(
            schedule=getattr(crawler, "schedule_json", None),
            previous_due_at=previous_next_due_at,
            completed_at=completed_at,
            cursor_watermark_at=cursor_watermark_at,
            completion_status=completion_status,
        )
        crawler.last_scheduled_at = previous_next_due_at
        if completion_status == "completed":
            crawler.last_success_at = completed_at
        else:
            crawler.last_failure_at = completed_at
        crawler.next_due_at = next_due_at
        request.completion_json = _completion_json_with_schedule_cursor_advancement(
            request=request,
            crawler=crawler,
            previous_next_due_at=previous_next_due_at,
            next_due_at=next_due_at,
            advanced_at=advanced_at,
            completed_at=completed_at,
            completion_status=completion_status,
        )
        request.schedule_cursor_processed_at = advanced_at
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            refresh(crawler)
        return _schedule_cursor_advancement_response(
            crawler=crawler,
            request=request,
            advancement_status="advanced",
            advanced_at=advanced_at,
            completion_status=completion_status,
            previous_next_due_at=previous_next_due_at,
            next_due_at=next_due_at,
            blockers=[],
            cursor_policy=_schedule_cursor_policy(getattr(crawler, "schedule_json", None), completion_status),
        )

    def advance_terminal_schedule_cursors(
        self,
        db: Session,
        *,
        limit: int = 20,
        now: datetime | None = None,
    ) -> dict[str, object]:
        cursor_limit = _bounded_limit(limit)
        advanced_at = _normalize_datetime(now or datetime.now(UTC))
        query = (
            db.query(GeneratedCrawlerAutomationRequest)
            .filter(GeneratedCrawlerAutomationRequest.automation_kind == "schedule")
            .filter(GeneratedCrawlerAutomationRequest.automation_status == "site_crawler_schedule_due")
            .filter(GeneratedCrawlerAutomationRequest.request_status.in_(("completed", "failed")))
            .filter(GeneratedCrawlerAutomationRequest.completed_at.isnot(None))
            .filter(GeneratedCrawlerAutomationRequest.schedule_cursor_processed_at.is_(None))
            .order_by(
                GeneratedCrawlerAutomationRequest.completed_at.asc(),
                GeneratedCrawlerAutomationRequest.id.asc(),
            )
        )
        with_for_update = getattr(query, "with_for_update", None)
        if callable(with_for_update):
            try:
                query = with_for_update(skip_locked=True)
            except TypeError:
                query = with_for_update()
        rows = query.limit(cursor_limit + 1).all()
        requests = rows[:cursor_limit]
        advancement_status_counts: dict[str, int] = {}
        request_profiles: list[dict[str, object]] = []
        processed_request_count = 0
        transient_error_count = 0

        for request in requests:
            request_id = _required_positive_int(getattr(request, "id", None), field_name="request_id")
            processed = False
            error_type = None
            try:
                result = self.advance_schedule_cursor_from_request(
                    db,
                    request_id=request_id,
                    now=advanced_at,
                )
                advancement_status = _low_cardinality_value(
                    result.get("advancement_status"),
                    fallback="unknown",
                )
                blockers = _low_cardinality_list(result.get("blockers"))
                if advancement_status in {"advanced", "already_advanced", "blocked"}:
                    request.schedule_cursor_processed_at = advanced_at
                    commit = getattr(db, "commit", None)
                    if callable(commit):
                        commit()
                    processed = True
                    processed_request_count += 1
            except (LookupError, ValueError) as exc:
                advancement_status = "error"
                blockers = [_low_cardinality_value(str(exc), fallback="cursor_gate_error")]
                error_type = type(exc).__name__
                request.schedule_cursor_processed_at = advanced_at
                commit = getattr(db, "commit", None)
                if callable(commit):
                    commit()
                processed = True
                processed_request_count += 1
            except Exception as exc:  # pragma: no cover - defensive runtime guard
                advancement_status = "transient_error"
                blockers = ["cursor_gate_exception"]
                error_type = type(exc).__name__
                transient_error_count += 1
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    rollback()

            advancement_status_counts[advancement_status] = (
                advancement_status_counts.get(advancement_status, 0) + 1
            )
            request_profiles.append(
                {
                    "request_id": request_id,
                    "run_key": getattr(request, "run_key", None),
                    "request_status": getattr(request, "request_status", None),
                    "completion_status": _schedule_request_completion_status(request),
                    "completed_at": _datetime_iso(getattr(request, "completed_at", None)),
                    "advancement_status": advancement_status,
                    "schedule_cursor_processed": processed,
                    "schedule_cursor_processed_at": _datetime_iso(
                        getattr(request, "schedule_cursor_processed_at", None)
                    ),
                    "blockers": blockers,
                    "error_type": error_type,
                }
            )

        return {
            "profile": GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_MAINTENANCE_PROFILE,
            "source": "generated_crawler_automation_requests",
            "cursor_limit": cursor_limit,
            "terminal_request_count": len(requests),
            "terminal_request_truncated": len(rows) > cursor_limit,
            "processed_request_count": processed_request_count,
            "advanced_request_count": advancement_status_counts.get("advanced", 0),
            "already_advanced_request_count": advancement_status_counts.get("already_advanced", 0),
            "blocked_request_count": advancement_status_counts.get("blocked", 0),
            "error_request_count": advancement_status_counts.get("error", 0),
            "transient_error_count": transient_error_count,
            "advancement_status_counts": dict(sorted(advancement_status_counts.items())),
            "cursor_maintenance_policy": {
                "profile": "generated-site-crawler-terminal-schedule-cursor-maintenance-policy-v1",
                "scan": "terminal_site_schedule_requests_without_processed_marker",
                "uses_existing_cursor_gate": True,
                "marks_processed_after_gate_result": ["advanced", "already_advanced", "blocked", "error"],
                "marks_processed_after_transient_exception": False,
                "launches_crawler": False,
                "claims_worker": False,
                "completes_request": False,
            },
            "requests": request_profiles,
            "limitations": [
                "cursor_maintenance_tick_only",
                "bounded_terminal_scan",
                "uses_existing_cursor_gate",
                "not_crawler_execution",
                "not_worker_claim",
                "not_completion_protocol",
                "not_auto_script_promotion",
                "request_json_not_returned",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
            ],
        }


def serialize_generated_site_crawler(row: GeneratedSiteCrawler) -> dict[str, object]:
    payload = serialize_generated_site_crawler_summary(row)
    payload.update(
        {
            "scope": row.scope_json,
            "seed_urls": row.seed_urls_json,
            "topic_objective": row.topic_objective_json,
            "schedule": row.schedule_json,
            "field_schema": row.field_schema_json,
            "quality_slo": row.quality_slo_json,
            "storage_policy": row.storage_policy_json,
            "review_note": row.review_note,
            "metadata": row.metadata_json,
            "limitations": [
                "control_plane_only",
                "not_schedule_daemon",
                "not_crawler_execution",
                "not_payload_writer",
                "not_storage_skip_decision",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
            ],
        }
    )
    return payload


def serialize_generated_site_crawler_summary(row: GeneratedSiteCrawler) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_REGISTRY_PROFILE,
        "id": row.id,
        "crawler_key": row.crawler_key,
        "apex_domain_id": row.apex_domain_id,
        "script_id": row.script_id,
        "latest_run_id": row.latest_run_id,
        "route_package_id": row.route_package_id,
        "site_name": row.site_name,
        "owner": row.owner,
        "status": row.status,
        "deployment_status": row.deployment_status,
        "schedule_status": row.schedule_status,
        "review_status": row.review_status,
        "storage_contract": _storage_contract_summary(row.storage_policy_json),
        "next_due_at": row.next_due_at.isoformat() if row.next_due_at else None,
        "last_scheduled_at": row.last_scheduled_at.isoformat() if row.last_scheduled_at else None,
        "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
        "last_failure_at": row.last_failure_at.isoformat() if row.last_failure_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "reviewer": row.reviewer,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def serialize_generated_site_crawler_payload(
    row: GeneratedSiteCrawlerPayload,
    *,
    idempotency_status: str,
    storage_policy: dict[str, object] | None = None,
    lsh_band_count: int | None = None,
) -> dict[str, object]:
    policy = storage_policy if storage_policy is not None else getattr(row, "storage_policy_json", {})
    payload = {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_WRITER_PROFILE,
        "id": getattr(row, "id", None),
        "site_crawler_id": row.site_crawler_id,
        "generated_run_id": row.generated_run_id,
        "script_id": row.script_id,
        "source_capture": {
            "kind": row.source_capture_kind,
            "id": row.source_capture_id,
        },
        "idempotency_status": idempotency_status,
        "idempotency_key": row.idempotency_key,
        "payload_storage_key": row.payload_storage_key,
        "payload_digest": row.payload_digest,
        "payload_size_bytes": row.payload_size_bytes,
        "payload_content_type": row.payload_content_type,
        "payload_kind": row.payload_kind,
        "payload_role": row.payload_role,
        "payload_storage_backend": row.payload_storage_backend,
        "payload_hash_algorithm": row.payload_hash_algorithm,
        "content_signature_algorithm": row.content_signature_algorithm,
        "content_signature": row.content_signature,
        "duplicate_of_payload_id": row.duplicate_of_payload_id,
        "near_duplicate_decision": row.near_duplicate_decision,
        "lsh_band_count": lsh_band_count,
        "storage_decision": row.storage_decision,
        "decision_reason": row.decision_reason,
        "template_noise_ratio": row.template_noise_ratio,
        "source_response_digest": row.source_response_digest,
        "schema_version": row.schema_version,
        "selector_version": row.selector_version,
        "storage_contract": _storage_contract_summary(policy if isinstance(policy, dict) else {}),
        "provenance_present": isinstance(row.provenance_json, dict) and bool(row.provenance_json),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
        "limitations": [
            "single_primary_payload_writer_gate",
            "payload_body_not_returned",
            "compact_provenance_only",
            "exact_normalized_signature_only",
            "minhash_lsh_index_writer_only",
            "not_payload_schema_migration",
            "not_near_duplicate_index_runtime",
            "not_crawler_executor",
        ],
    }
    return payload


def _removed_payload_lsh_candidate_profile(
    *,
    limit: int,
    site_crawler_id: int | None,
    generated_run_id: int | None,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_CANDIDATE_PROFILE,
        "source": "generated_site_crawler_payloads",
        "source_status": "skipped_removed_ledger",
        "ledger_table": None,
        "removed_table": "generated_site_crawler_payload_lsh_bands",
        "removed_ledger_table_query": False,
        "limit": limit,
        "site_crawler_id_filter": site_crawler_id,
        "generated_run_id_filter": generated_run_id,
        "sampled_band_count": 0,
        "band_truncated": False,
        "candidate_band_lookup_count": 0,
        "candidate_band_lookup_limit": limit,
        "candidate_band_lookup_truncated_count": 0,
        "candidate_pair_count": 0,
        "same_crawler_candidate_pair_count": 0,
        "cross_crawler_candidate_pair_count": 0,
        "multi_band_candidate_pair_count": 0,
        "candidate_strength_counts": {},
        "band_collision_counts": {},
        "candidate_profiles": [],
        "profile_policy": {
            "read_model": "removed_lsh_band_ledger_skipped",
            "candidate_generation_only": True,
            "candidate_verification_evidence_only": True,
            "removed_ledger_table_query": False,
            "reads_payload_body": False,
            "returns_payload_storage_key": False,
            "storage_skip_decision": False,
            "payload_delete_decision": False,
        },
        "limitations": [
            "generated_site_crawler_payload_lsh_band_ledger_removed",
            "no_persisted_lsh_band_rows",
            "candidate_generation_unavailable_without_lsh_band_ledger",
            "not_similarity_verification",
            "not_payload_level_similarity_verification",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_semantic_dedupe_runtime",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _removed_payload_lsh_similarity_verification_profile(
    *,
    candidate_profile: dict[str, object],
    max_payload_bytes: int,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_PROFILE,
        "source": "generated_site_crawler_payloads",
        "source_status": "skipped_removed_ledger",
        "ledger_table": None,
        "removed_table": "generated_site_crawler_payload_lsh_bands",
        "removed_ledger_table_query": False,
        "limit": candidate_profile.get("limit"),
        "site_crawler_id_filter": candidate_profile.get("site_crawler_id_filter"),
        "generated_run_id_filter": candidate_profile.get("generated_run_id_filter"),
        "max_payload_bytes": max_payload_bytes,
        "candidate_pair_count": 0,
        "verified_candidate_pair_count": 0,
        "payload_read_count": 0,
        "payload_read_bytes": 0,
        "verification_status_counts": {"skipped_removed_ledger": 1},
        "similarity_bucket_counts": {},
        "candidate_profiles": [],
        "candidate_source": {
            "profile": candidate_profile.get("profile"),
            "source_status": candidate_profile.get("source_status"),
            "removed_table": candidate_profile.get("removed_table"),
            "sampled_band_count": 0,
            "candidate_band_lookup_count": 0,
            "candidate_band_lookup_truncated_count": 0,
            "multi_band_candidate_pair_count": 0,
        },
        "profile_policy": {
            "read_model": "removed_lsh_band_ledger_skipped",
            "candidate_verification_evidence_only": True,
            "removed_lsh_band_ledger_table_query": False,
            "reads_payload_body": False,
            "returns_payload_body": False,
            "returns_payload_storage_key": False,
            "storage_skip_decision": False,
            "payload_delete_decision": False,
        },
        "limitations": [
            "generated_site_crawler_payload_lsh_band_ledger_removed",
            "no_persisted_lsh_band_rows",
            "candidate_verification_unavailable_without_lsh_band_ledger",
            "payload_storage_key_not_returned",
            "payload_body_not_returned",
            "not_semantic_similarity",
            "not_embedding_similarity",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_semantic_dedupe_runtime",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _removed_payload_lsh_similarity_verification_ledger_profile(
    *,
    verification_profile: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_LSH_SIMILARITY_VERIFICATION_LEDGER_PROFILE,
        "source": "generated_site_crawler_payloads",
        "source_status": "skipped_removed_ledger",
        "ledger_table": None,
        "removed_table": "generated_site_crawler_payload_similarity_verifications",
        "removed_candidate_table": "generated_site_crawler_payload_lsh_bands",
        "removed_ledger_table_query": False,
        "limit": verification_profile.get("limit"),
        "site_crawler_id_filter": verification_profile.get("site_crawler_id_filter"),
        "generated_run_id_filter": verification_profile.get("generated_run_id_filter"),
        "max_payload_bytes": verification_profile.get("max_payload_bytes"),
        "candidate_pair_count": verification_profile.get("candidate_pair_count", 0),
        "verified_candidate_pair_count": verification_profile.get("verified_candidate_pair_count", 0),
        "recorded_verification_count": 0,
        "already_recorded_verification_count": 0,
        "skipped_verification_count": 0,
        "verification_status_counts": {"skipped_removed_ledger": 1},
        "ledger_profiles": [],
        "ledger_policy": {
            "candidate_verification_evidence_only": True,
            "similarity_verification_ledger_write": False,
            "removed_similarity_verification_ledger_table_query": False,
            "storage_skip_decision": False,
            "payload_delete_decision": False,
            "returns_payload_body": False,
            "returns_payload_storage_key": False,
        },
        "limitations": [
            "generated_site_crawler_payload_lsh_band_ledger_removed",
            "generated_site_crawler_payload_similarity_verification_ledger_removed",
            "no_persisted_lsh_band_rows",
            "no_persisted_similarity_verification_rows",
            "payload_storage_key_not_returned",
            "payload_body_not_returned",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_semantic_dedupe_runtime",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _removed_payload_similarity_storage_gate_preview(
    *,
    limit: int,
    site_crawler_id: int | None,
    min_similarity_score: float,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_SIMILARITY_STORAGE_GATE_PREVIEW_PROFILE,
        "source": "generated_site_crawler_payloads",
        "source_status": "skipped_removed_ledger",
        "ledger_table": None,
        "removed_table": "generated_site_crawler_payload_similarity_verifications",
        "removed_ledger_table_query": False,
        "limit": limit,
        "site_crawler_id_filter": site_crawler_id,
        "min_similarity_score": min_similarity_score,
        "sampled_verification_count": 0,
        "verification_truncated": False,
        "would_skip_payload_count": 0,
        "verification_status_counts": {"skipped_removed_ledger": 1},
        "similarity_bucket_counts": {},
        "candidate_profiles": [],
        "gate_policy": {
            "preview_only": True,
            "storage_skip_decision": False,
            "payload_delete_decision": False,
            "requires_explicit_storage_policy_gate": True,
            "removed_similarity_verification_ledger_table_query": False,
            "returns_payload_body": False,
            "returns_payload_storage_key": False,
        },
        "limitations": [
            "generated_site_crawler_payload_similarity_verification_ledger_removed",
            "no_persisted_similarity_verification_rows",
            "dry_run_only",
            "not_payload_writer_gate",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "payload_storage_key_not_returned",
            "payload_body_not_returned",
            "not_semantic_dedupe_runtime",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _serialize_payload_pressure_row(row: GeneratedSiteCrawlerPayload) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "source_capture": {
            "kind": getattr(row, "source_capture_kind", None),
            "id": getattr(row, "source_capture_id", None),
        },
        "payload_kind": getattr(row, "payload_kind", None),
        "payload_role": getattr(row, "payload_role", None),
        "payload_size_bytes": getattr(row, "payload_size_bytes", None),
        "payload_content_type": getattr(row, "payload_content_type", None),
        "payload_digest_prefix": _digest_prefix(getattr(row, "payload_digest", None)),
        "content_signature_algorithm": getattr(row, "content_signature_algorithm", None),
        "content_signature_prefix": _digest_prefix(getattr(row, "content_signature", None)),
        "duplicate_of_payload_id": getattr(row, "duplicate_of_payload_id", None),
        "storage_decision": getattr(row, "storage_decision", None),
        "decision_reason": getattr(row, "decision_reason", None),
        "near_duplicate_decision": getattr(row, "near_duplicate_decision", None),
        "template_noise_bucket": _template_noise_ratio_bucket(getattr(row, "template_noise_ratio", None)),
        "schema_version": getattr(row, "schema_version", None),
        "selector_version": getattr(row, "selector_version", None),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _serialize_lsh_candidate_pair(
    row: GeneratedSiteCrawlerPayloadLshBand,
    candidate: GeneratedSiteCrawlerPayloadLshBand,
    *,
    same_crawler: bool,
) -> dict[str, object]:
    return {
        "payload_id": getattr(row, "payload_id", None),
        "candidate_payload_id": getattr(candidate, "payload_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "candidate_site_crawler_id": getattr(candidate, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "candidate_generated_run_id": getattr(candidate, "generated_run_id", None),
        "same_crawler": same_crawler,
        "band_index": getattr(row, "band_index", None),
        "band_hash_prefix": _plain_hash_prefix(getattr(row, "band_hash", None)),
        "content_signature_prefix": _digest_prefix(getattr(row, "content_signature", None)),
        "candidate_content_signature_prefix": _digest_prefix(getattr(candidate, "content_signature", None)),
        "shingle_count_bucket": _count_bucket(getattr(row, "shingle_count", None)),
        "candidate_shingle_count_bucket": _count_bucket(getattr(candidate, "shingle_count", None)),
        "minhash_permutation_count": getattr(row, "minhash_permutation_count", None),
        "lsh_band_count": getattr(row, "lsh_band_count", None),
        "candidate_generation_only": True,
        "payload_storage_key_returned": False,
        "raw_payload_returned": False,
    }


def _verify_lsh_candidate_payload_similarity(
    db: Session,
    *,
    get_bytes,
    candidate: dict[str, object],
    max_payload_bytes: int,
) -> dict[str, object]:
    payload_id = _optional_positive_int(candidate.get("payload_id"), field_name="payload_id")
    candidate_payload_id = _optional_positive_int(
        candidate.get("candidate_payload_id"),
        field_name="candidate_payload_id",
    )
    base_profile = {
        "payload_id": payload_id,
        "candidate_payload_id": candidate_payload_id,
        "site_crawler_id": candidate.get("site_crawler_id"),
        "candidate_site_crawler_id": candidate.get("candidate_site_crawler_id"),
        "same_crawler": bool(candidate.get("same_crawler")),
        "shared_lsh_band_count": candidate.get("shared_lsh_band_count"),
        "lsh_band_overlap_ratio": candidate.get("lsh_band_overlap_ratio"),
        "lsh_band_overlap_ratio_bucket": candidate.get("lsh_band_overlap_ratio_bucket"),
        "candidate_strength_bucket": candidate.get("candidate_strength_bucket"),
        "candidate_review_status": candidate.get("candidate_review_status"),
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
        "candidate_verification_evidence_only": True,
    }
    if payload_id is None or candidate_payload_id is None:
        return {
            **base_profile,
            "verification_status": "invalid_candidate_payload_id",
            "similarity_score": None,
            "similarity_bucket": "unknown",
            "payload_read_count": 0,
            "payload_read_bytes": 0,
        }
    payload_row = _payload_row_by_id(db, payload_id)
    candidate_row = _payload_row_by_id(db, candidate_payload_id)
    blocker = _payload_similarity_read_blocker(
        payload_row=payload_row,
        candidate_row=candidate_row,
        max_payload_bytes=max_payload_bytes,
    )
    if blocker is not None:
        return {
            **base_profile,
            "verification_status": blocker,
            "similarity_score": None,
            "similarity_bucket": "unknown",
            "payload_digest_prefix": _digest_prefix(getattr(payload_row, "payload_digest", None)),
            "candidate_payload_digest_prefix": _digest_prefix(getattr(candidate_row, "payload_digest", None)),
            "payload_size_bucket": _count_bucket(getattr(payload_row, "payload_size_bytes", None)),
            "candidate_payload_size_bucket": _count_bucket(getattr(candidate_row, "payload_size_bytes", None)),
            "payload_read_count": 0,
            "payload_read_bytes": 0,
        }
    payload_key = str(getattr(payload_row, "payload_storage_key"))
    candidate_key = str(getattr(candidate_row, "payload_storage_key"))
    try:
        payload_bytes = get_bytes(payload_key)
        candidate_bytes = get_bytes(candidate_key)
    except Exception:
        return {
            **base_profile,
            "verification_status": "payload_read_failed",
            "similarity_score": None,
            "similarity_bucket": "unknown",
            "payload_digest_prefix": _digest_prefix(getattr(payload_row, "payload_digest", None)),
            "candidate_payload_digest_prefix": _digest_prefix(getattr(candidate_row, "payload_digest", None)),
            "payload_read_count": 0,
            "payload_read_bytes": 0,
        }
    if len(payload_bytes) > max_payload_bytes or len(candidate_bytes) > max_payload_bytes:
        return {
            **base_profile,
            "verification_status": "payload_read_exceeded_max_bytes",
            "similarity_score": None,
            "similarity_bucket": "unknown",
            "payload_digest_prefix": _digest_prefix(getattr(payload_row, "payload_digest", None)),
            "candidate_payload_digest_prefix": _digest_prefix(getattr(candidate_row, "payload_digest", None)),
            "payload_read_count": 2,
            "payload_read_bytes": len(payload_bytes) + len(candidate_bytes),
        }
    similarity_score = _payload_shingle_jaccard_similarity(
        payload_bytes,
        candidate_bytes,
        content_type=str(getattr(payload_row, "payload_content_type", "") or "application/octet-stream"),
        candidate_content_type=str(
            getattr(candidate_row, "payload_content_type", "") or "application/octet-stream"
        ),
    )
    similarity_bucket = _similarity_score_bucket(similarity_score)
    return {
        **base_profile,
        "verification_status": _payload_similarity_verification_status(similarity_score),
        "similarity_score": similarity_score,
        "similarity_bucket": similarity_bucket,
        "payload_digest_prefix": _digest_prefix(getattr(payload_row, "payload_digest", None)),
        "candidate_payload_digest_prefix": _digest_prefix(getattr(candidate_row, "payload_digest", None)),
        "payload_size_bucket": _count_bucket(getattr(payload_row, "payload_size_bytes", None)),
        "candidate_payload_size_bucket": _count_bucket(getattr(candidate_row, "payload_size_bytes", None)),
        "payload_read_count": 2,
        "payload_read_bytes": len(payload_bytes) + len(candidate_bytes),
    }


def _payload_minimized_field_evidence_rows(row: GeneratedSiteCrawlerPayload) -> list[dict[str, object]]:
    provenance = getattr(row, "provenance_json", None)
    if not isinstance(provenance, dict):
        return []
    fields: list[dict[str, object]] = []
    for key in FIELD_EVIDENCE_PROVENANCE_KEYS:
        evidence = provenance.get(key)
        if not isinstance(evidence, dict):
            continue
        if evidence.get("profile") != "generated-site-crawler-field-evidence-minimized-v1":
            continue
        for item in evidence.get("fields", []):
            if not isinstance(item, dict):
                continue
            field = _compact_minimized_field_evidence_row(item)
            if field is not None:
                fields.append(field)
    return fields


def _compact_minimized_field_evidence_row(value: dict[str, object]) -> dict[str, object] | None:
    field_name_hash = value.get("field_name_hash_prefix")
    if not field_name_hash:
        return None
    field: dict[str, object] = {
        "field_name": _low_cardinality_value(value.get("field_name"), fallback="unknown"),
        "field_name_hash_prefix": _plain_hash_prefix(str(field_name_hash)),
        "present": bool(value.get("present", False)),
        "non_empty": bool(value.get("non_empty", False)),
        "raw_value_returned": False,
    }
    if value.get("value_digest_prefix"):
        field["value_digest_prefix"] = _plain_hash_prefix(str(value.get("value_digest_prefix")))
    if value.get("confidence_bucket"):
        field["confidence_bucket"] = _low_cardinality_value(value.get("confidence_bucket"), fallback="unknown")
    if value.get("evidence_source_bucket"):
        field["evidence_source_bucket"] = _low_cardinality_value(value.get("evidence_source_bucket"), fallback="unknown")
    if value.get("value_length_bucket"):
        field["value_length_bucket"] = _low_cardinality_value(value.get("value_length_bucket"), fallback="unknown")
    return field


def _serialize_shared_field_similarity_evidence(
    field: dict[str, object],
    candidate_field: dict[str, object],
) -> dict[str, object]:
    return {
        "field_name": field.get("field_name"),
        "field_name_hash_prefix": field.get("field_name_hash_prefix"),
        "value_digest_prefix": field.get("value_digest_prefix"),
        "payload_confidence_bucket": field.get("confidence_bucket"),
        "candidate_confidence_bucket": candidate_field.get("confidence_bucket"),
        "value_length_bucket": field.get("value_length_bucket"),
        "raw_value_returned": False,
    }


def _finalize_field_similarity_candidate_profile(pair: dict[str, object]) -> dict[str, object]:
    shared_count = int(pair.get("shared_field_digest_count", 0))
    return {
        "payload_id": pair.get("payload_id"),
        "candidate_payload_id": pair.get("candidate_payload_id"),
        "site_crawler_id": pair.get("site_crawler_id"),
        "candidate_site_crawler_id": pair.get("candidate_site_crawler_id"),
        "same_crawler": pair.get("same_crawler"),
        "shared_field_digest_count": shared_count,
        "field_similarity_strength_bucket": _field_similarity_strength_bucket(shared_count),
        "shared_fields": pair.get("shared_fields", []),
        "candidate_generation_reason": "shared_minimized_field_value_digest",
        "payload_storage_key_returned": False,
        "raw_field_values_returned": False,
    }


def _serialize_field_similarity_storage_gate_preview_row(
    candidate: dict[str, object],
    *,
    min_shared_field_digest_count: int,
    include_cross_crawler: bool,
) -> dict[str, object]:
    payload_id = _optional_positive_int(candidate.get("payload_id"), field_name="payload_id")
    candidate_payload_id = _optional_positive_int(
        candidate.get("candidate_payload_id"),
        field_name="candidate_payload_id",
    )
    payload_ids = sorted(
        [value for value in (payload_id, candidate_payload_id) if value is not None],
        reverse=True,
    )
    would_skip_payload_id = payload_ids[0] if payload_ids else payload_id
    duplicate_of_payload_id = payload_ids[1] if len(payload_ids) > 1 else candidate_payload_id
    return {
        "would_skip_payload_id": would_skip_payload_id,
        "duplicate_of_payload_id": duplicate_of_payload_id,
        "payload_id": payload_id,
        "candidate_payload_id": candidate_payload_id,
        "site_crawler_id": candidate.get("site_crawler_id"),
        "candidate_site_crawler_id": candidate.get("candidate_site_crawler_id"),
        "same_crawler": candidate.get("same_crawler"),
        "shared_field_digest_count": candidate.get("shared_field_digest_count"),
        "min_shared_field_digest_count": min_shared_field_digest_count,
        "field_similarity_strength_bucket": candidate.get("field_similarity_strength_bucket"),
        "shared_fields": candidate.get("shared_fields", []),
        "preview_decision": "would_skip_by_field_similarity",
        "candidate_generation_reason": candidate.get("candidate_generation_reason"),
        "include_cross_crawler": include_cross_crawler,
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
        "raw_field_values_returned": False,
    }


def _field_similarity_strength_bucket(shared_count: int) -> str:
    if shared_count >= 5:
        return "many_fields"
    if shared_count >= 2:
        return "multiple_fields"
    if shared_count == 1:
        return "single_field"
    return "none"


def _bounded_min_shared_field_digest_count(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("min_shared_field_digest_count must be a positive integer")
    if value < 1:
        raise ValueError("min_shared_field_digest_count must be a positive integer")
    if value > 50:
        raise ValueError("min_shared_field_digest_count must be <= 50")
    return value


def _similarity_verification_row_from_profile(
    profile: dict[str, object],
    *,
    source_profile: str,
    max_payload_bytes: int,
) -> GeneratedSiteCrawlerPayloadSimilarityVerification | None:
    payload_id = _optional_positive_int(profile.get("payload_id"), field_name="payload_id")
    candidate_payload_id = _optional_positive_int(
        profile.get("candidate_payload_id"),
        field_name="candidate_payload_id",
    )
    if payload_id is None or candidate_payload_id is None:
        return None
    verification_key = _similarity_verification_key(
        payload_id=payload_id,
        candidate_payload_id=candidate_payload_id,
        source_profile=source_profile,
        max_payload_bytes=max_payload_bytes,
    )
    evidence = {
        "profile": "generated-site-crawler-payload-similarity-verification-evidence-v1",
        "source_profile": source_profile,
        "similarity_algorithm": "normalized-token-shingle-jaccard-v1",
        "payload_digest_prefix": profile.get("payload_digest_prefix"),
        "candidate_payload_digest_prefix": profile.get("candidate_payload_digest_prefix"),
        "payload_size_bucket": profile.get("payload_size_bucket"),
        "candidate_payload_size_bucket": profile.get("candidate_payload_size_bucket"),
        "lsh_band_overlap_ratio_bucket": profile.get("lsh_band_overlap_ratio_bucket"),
        "candidate_strength_bucket": profile.get("candidate_strength_bucket"),
        "candidate_review_status": profile.get("candidate_review_status"),
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
        "storage_skip_decision": False,
        "payload_delete_decision": False,
    }
    return GeneratedSiteCrawlerPayloadSimilarityVerification(
        verification_key=verification_key,
        payload_id=payload_id,
        candidate_payload_id=candidate_payload_id,
        site_crawler_id=_optional_positive_int(profile.get("site_crawler_id"), field_name="site_crawler_id"),
        candidate_site_crawler_id=_optional_positive_int(
            profile.get("candidate_site_crawler_id"),
            field_name="candidate_site_crawler_id",
        ),
        source_profile=source_profile,
        verification_status=_low_cardinality_value(profile.get("verification_status"), fallback="unknown"),
        similarity_score=_optional_row_ratio(profile.get("similarity_score")),
        similarity_bucket=_low_cardinality_value(profile.get("similarity_bucket"), fallback="unknown"),
        shared_lsh_band_count=_optional_non_negative_row_int(profile.get("shared_lsh_band_count")),
        lsh_band_overlap_ratio=_optional_row_ratio(profile.get("lsh_band_overlap_ratio")),
        max_payload_bytes=max_payload_bytes,
        payload_read_bytes=_optional_non_negative_row_int(profile.get("payload_read_bytes")) or 0,
        evidence_json=evidence,
    )


def _serialize_similarity_verification_ledger_row(
    row: GeneratedSiteCrawlerPayloadSimilarityVerification,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "verification_key_prefix": _plain_hash_prefix(getattr(row, "verification_key", None)),
        "payload_id": getattr(row, "payload_id", None),
        "candidate_payload_id": getattr(row, "candidate_payload_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "candidate_site_crawler_id": getattr(row, "candidate_site_crawler_id", None),
        "source_profile": getattr(row, "source_profile", None),
        "verification_status": getattr(row, "verification_status", None),
        "similarity_score": getattr(row, "similarity_score", None),
        "similarity_bucket": getattr(row, "similarity_bucket", None),
        "shared_lsh_band_count": getattr(row, "shared_lsh_band_count", None),
        "lsh_band_overlap_ratio": getattr(row, "lsh_band_overlap_ratio", None),
        "max_payload_bytes": getattr(row, "max_payload_bytes", None),
        "payload_read_bytes": getattr(row, "payload_read_bytes", None),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
    }


def _serialize_similarity_storage_gate_preview_row(
    row: GeneratedSiteCrawlerPayloadSimilarityVerification,
    *,
    min_similarity_score: float,
) -> dict[str, object]:
    payload_id = _optional_positive_int(getattr(row, "payload_id", None), field_name="payload_id")
    candidate_payload_id = _optional_positive_int(
        getattr(row, "candidate_payload_id", None),
        field_name="candidate_payload_id",
    )
    duplicate_of_payload_id = None
    would_skip_payload_id = None
    if payload_id is not None and candidate_payload_id is not None:
        duplicate_of_payload_id = min(payload_id, candidate_payload_id)
        would_skip_payload_id = max(payload_id, candidate_payload_id)
    return {
        "verification_id": getattr(row, "id", None),
        "verification_key_prefix": _plain_hash_prefix(getattr(row, "verification_key", None)),
        "would_skip_payload_id": would_skip_payload_id,
        "duplicate_of_payload_id": duplicate_of_payload_id,
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "candidate_site_crawler_id": getattr(row, "candidate_site_crawler_id", None),
        "verification_status": getattr(row, "verification_status", None),
        "similarity_score": getattr(row, "similarity_score", None),
        "similarity_bucket": getattr(row, "similarity_bucket", None),
        "min_similarity_score": min_similarity_score,
        "shared_lsh_band_count": getattr(row, "shared_lsh_band_count", None),
        "lsh_band_overlap_ratio": getattr(row, "lsh_band_overlap_ratio", None),
        "recommended_decision": "would_skip_as_verified_similar_payload",
        "preview_only": True,
        "storage_skip_decision_written": False,
        "payload_delete_decision_written": False,
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _similarity_verification_key(
    *,
    payload_id: int,
    candidate_payload_id: int,
    source_profile: str,
    max_payload_bytes: int,
) -> str:
    first_payload_id, second_payload_id = sorted((payload_id, candidate_payload_id))
    raw_key = f"{source_profile}:{first_payload_id}:{second_payload_id}:{max_payload_bytes}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _serialize_payload_schema_compatibility_row(
    row: GeneratedSiteCrawlerPayload,
    *,
    expected_schema_version: str | None,
    expected_selector_version: str | None,
) -> dict[str, object]:
    schema_version = _version_value(getattr(row, "schema_version", None))
    selector_version = _version_value(getattr(row, "selector_version", None))
    return {
        "id": getattr(row, "id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "payload_kind": getattr(row, "payload_kind", None),
        "payload_role": getattr(row, "payload_role", None),
        "storage_decision": getattr(row, "storage_decision", None),
        "decision_reason": getattr(row, "decision_reason", None),
        "schema_version": None if schema_version == "missing" else schema_version,
        "selector_version": None if selector_version == "missing" else selector_version,
        "schema_compatibility": _version_compatibility_status(
            observed=schema_version,
            expected=expected_schema_version,
        ),
        "selector_compatibility": _version_compatibility_status(
            observed=selector_version,
            expected=expected_selector_version,
        ),
        "payload_digest_prefix": _digest_prefix(getattr(row, "payload_digest", None)),
        "content_signature_prefix": _digest_prefix(getattr(row, "content_signature", None)),
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _serialize_payload_quality_trend_row(
    row: GeneratedSiteCrawlerPayload,
    *,
    expected_schema_version: str | None,
    expected_selector_version: str | None,
    max_template_noise_ratio: float | None,
) -> dict[str, object]:
    schema_version = _version_value(getattr(row, "schema_version", None))
    selector_version = _version_value(getattr(row, "selector_version", None))
    template_noise_ratio = _optional_row_ratio(getattr(row, "template_noise_ratio", None))
    return {
        "id": getattr(row, "id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "created_day": _payload_quality_day_key(getattr(row, "created_at", None)),
        "payload_kind": getattr(row, "payload_kind", None),
        "payload_role": getattr(row, "payload_role", None),
        "payload_size_bytes": getattr(row, "payload_size_bytes", None),
        "storage_decision": getattr(row, "storage_decision", None),
        "decision_reason": getattr(row, "decision_reason", None),
        "near_duplicate_decision": getattr(row, "near_duplicate_decision", None),
        "template_noise_bucket": _template_noise_ratio_bucket(getattr(row, "template_noise_ratio", None)),
        "template_noise_over_policy": (
            template_noise_ratio > max_template_noise_ratio
            if template_noise_ratio is not None and max_template_noise_ratio is not None
            else None
        ),
        "schema_compatibility": _version_compatibility_status(
            observed=schema_version,
            expected=expected_schema_version,
        ),
        "selector_compatibility": _version_compatibility_status(
            observed=selector_version,
            expected=expected_selector_version,
        ),
        "payload_digest_prefix": _digest_prefix(getattr(row, "payload_digest", None)),
        "content_signature_prefix": _digest_prefix(getattr(row, "content_signature", None)),
    }


def _new_payload_quality_bucket(bucket: str) -> dict[str, object]:
    return {
        "bucket": bucket,
        "payload_count": 0,
        "stored_payload_count": 0,
        "skipped_payload_count": 0,
        "rejected_payload_count": 0,
        "duplicate_signature_skipped_count": 0,
        "signature_present_count": 0,
        "schema_missing_count": 0,
        "selector_missing_count": 0,
        "schema_mismatch_count": 0,
        "selector_mismatch_count": 0,
        "template_noise_observed_count": 0,
        "template_noise_over_policy_count": 0,
        "template_noise_sum": 0.0,
        "observed_payload_bytes": 0,
        "stored_payload_bytes": 0,
        "avoided_object_write_bytes": 0,
        "storage_decision_counts": {},
        "decision_reason_counts": {},
        "near_duplicate_decision_counts": {},
        "template_noise_bucket_counts": {},
    }


def _add_payload_quality_observation(
    bucket: dict[str, object],
    row: GeneratedSiteCrawlerPayload,
    *,
    expected_schema_version: str | None,
    expected_selector_version: str | None,
    max_template_noise_ratio: float | None,
) -> None:
    storage_decision = _low_cardinality_value(getattr(row, "storage_decision", None), fallback="unknown")
    decision_reason = _low_cardinality_value(getattr(row, "decision_reason", None), fallback="unknown")
    near_duplicate_decision = _low_cardinality_value(
        getattr(row, "near_duplicate_decision", None),
        fallback="none",
    )
    schema_version = _version_value(getattr(row, "schema_version", None))
    selector_version = _version_value(getattr(row, "selector_version", None))
    schema_status = _version_compatibility_status(observed=schema_version, expected=expected_schema_version)
    selector_status = _version_compatibility_status(observed=selector_version, expected=expected_selector_version)
    template_noise_ratio = _optional_row_ratio(getattr(row, "template_noise_ratio", None))
    template_noise_bucket = _template_noise_ratio_bucket(getattr(row, "template_noise_ratio", None))

    _increment_bucket_int(bucket, "payload_count")
    _increment_count(_bucket_counts(bucket, "storage_decision_counts"), storage_decision)
    _increment_count(_bucket_counts(bucket, "decision_reason_counts"), decision_reason)
    _increment_count(_bucket_counts(bucket, "near_duplicate_decision_counts"), near_duplicate_decision)
    _increment_count(_bucket_counts(bucket, "template_noise_bucket_counts"), template_noise_bucket)

    if storage_decision == "stored":
        _increment_bucket_int(bucket, "stored_payload_count")
    elif storage_decision == "skipped":
        _increment_bucket_int(bucket, "skipped_payload_count")
    elif storage_decision == "rejected":
        _increment_bucket_int(bucket, "rejected_payload_count")
    if near_duplicate_decision == "skipped_exact_signature_match":
        _increment_bucket_int(bucket, "duplicate_signature_skipped_count")
    if getattr(row, "content_signature", None):
        _increment_bucket_int(bucket, "signature_present_count")
    if schema_status == "missing":
        _increment_bucket_int(bucket, "schema_missing_count")
    elif schema_status == "mismatch":
        _increment_bucket_int(bucket, "schema_mismatch_count")
    if selector_status == "missing":
        _increment_bucket_int(bucket, "selector_missing_count")
    elif selector_status == "mismatch":
        _increment_bucket_int(bucket, "selector_mismatch_count")
    if template_noise_ratio is not None:
        _increment_bucket_int(bucket, "template_noise_observed_count")
        bucket["template_noise_sum"] = float(bucket["template_noise_sum"]) + template_noise_ratio
        if max_template_noise_ratio is not None and template_noise_ratio > max_template_noise_ratio:
            _increment_bucket_int(bucket, "template_noise_over_policy_count")

    payload_size = _optional_non_negative_row_int(getattr(row, "payload_size_bytes", None))
    if payload_size is not None:
        bucket["observed_payload_bytes"] = int(bucket["observed_payload_bytes"]) + payload_size
        if storage_decision == "stored":
            bucket["stored_payload_bytes"] = int(bucket["stored_payload_bytes"]) + payload_size
        elif storage_decision in {"skipped", "rejected"}:
            bucket["avoided_object_write_bytes"] = int(bucket["avoided_object_write_bytes"]) + payload_size


def _finalize_payload_quality_bucket(bucket: dict[str, object]) -> dict[str, object]:
    payload_count = int(bucket["payload_count"])
    stored_payload_count = int(bucket["stored_payload_count"])
    skipped_payload_count = int(bucket["skipped_payload_count"])
    rejected_payload_count = int(bucket["rejected_payload_count"])
    template_noise_observed_count = int(bucket["template_noise_observed_count"])
    return {
        "bucket": bucket["bucket"],
        "payload_count": payload_count,
        "stored_payload_count": stored_payload_count,
        "skipped_payload_count": skipped_payload_count,
        "rejected_payload_count": rejected_payload_count,
        "stored_payload_rate": _ratio_or_zero(stored_payload_count, payload_count),
        "skipped_payload_rate": _ratio_or_zero(skipped_payload_count, payload_count),
        "rejected_payload_rate": _ratio_or_zero(rejected_payload_count, payload_count),
        "duplicate_signature_skipped_count": int(bucket["duplicate_signature_skipped_count"]),
        "signature_present_count": int(bucket["signature_present_count"]),
        "schema_missing_count": int(bucket["schema_missing_count"]),
        "selector_missing_count": int(bucket["selector_missing_count"]),
        "schema_mismatch_count": int(bucket["schema_mismatch_count"]),
        "selector_mismatch_count": int(bucket["selector_mismatch_count"]),
        "template_noise_observed_count": template_noise_observed_count,
        "template_noise_over_policy_count": int(bucket["template_noise_over_policy_count"]),
        "average_template_noise_ratio": (
            round(float(bucket["template_noise_sum"]) / template_noise_observed_count, 4)
            if template_noise_observed_count
            else None
        ),
        "observed_payload_bytes": int(bucket["observed_payload_bytes"]),
        "stored_payload_bytes": int(bucket["stored_payload_bytes"]),
        "avoided_object_write_bytes": int(bucket["avoided_object_write_bytes"]),
        "storage_decision_counts": dict(sorted(_bucket_counts(bucket, "storage_decision_counts").items())),
        "decision_reason_counts": dict(sorted(_bucket_counts(bucket, "decision_reason_counts").items())),
        "near_duplicate_decision_counts": dict(
            sorted(_bucket_counts(bucket, "near_duplicate_decision_counts").items())
        ),
        "template_noise_bucket_counts": dict(sorted(_bucket_counts(bucket, "template_noise_bucket_counts").items())),
    }


def _payload_quality_findings(overall_profile: dict[str, object]) -> list[str]:
    findings: list[str] = []
    if _int_profile_value(overall_profile.get("rejected_payload_count")):
        findings.append("rejected_payloads_observed")
    if _int_profile_value(overall_profile.get("skipped_payload_count")):
        findings.append("skipped_payloads_observed")
    if _int_profile_value(overall_profile.get("duplicate_signature_skipped_count")):
        findings.append("duplicate_signature_skip_observed")
    if _int_profile_value(overall_profile.get("template_noise_over_policy_count")):
        findings.append("template_noise_over_policy_observed")
    if _int_profile_value(overall_profile.get("schema_missing_count")):
        findings.append("schema_version_missing")
    if _int_profile_value(overall_profile.get("selector_missing_count")):
        findings.append("selector_version_missing")
    if _int_profile_value(overall_profile.get("schema_mismatch_count")):
        findings.append("schema_version_mismatch")
    if _int_profile_value(overall_profile.get("selector_mismatch_count")):
        findings.append("selector_version_mismatch")
    return findings


def _payload_quality_alert_thresholds(*, min_payload_count: int) -> dict[str, object]:
    return {
        "min_payload_count": min_payload_count,
        "warning_rejected_payload_rate": 0.2,
        "critical_rejected_payload_rate": 0.5,
        "warning_stored_payload_rate_floor": 0.7,
        "critical_stored_payload_rate_floor": 0.4,
        "warning_schema_selector_issue_rate": 0.1,
        "critical_schema_selector_issue_rate": 0.3,
        "warning_template_noise_over_policy_rate": 0.1,
        "critical_template_noise_over_policy_rate": 0.3,
        "warning_duplicate_signature_skip_rate": 0.1,
    }


def _payload_quality_alerts(
    quality_trend: dict[str, object],
    *,
    min_payload_count: int,
) -> list[dict[str, object]]:
    payload_count = _int_profile_value(quality_trend.get("payload_count"))
    thresholds = _payload_quality_alert_thresholds(min_payload_count=min_payload_count)
    if payload_count < min_payload_count:
        return [
            {
                "alert_name": "insufficient_payload_evidence",
                "severity": "info",
                "observed_value": payload_count,
                "threshold": min_payload_count,
                "recommended_action": "collect_more_payload_ledger_rows",
            }
        ]
    alerts: list[dict[str, object]] = []
    rejected_rate = _float_profile_value(quality_trend.get("rejected_payload_rate"))
    stored_rate = _float_profile_value(quality_trend.get("stored_payload_rate"))
    schema_selector_issue_count = sum(
        _int_profile_value(quality_trend.get(key))
        for key in (
            "schema_missing_count",
            "schema_mismatch_count",
            "selector_missing_count",
            "selector_mismatch_count",
        )
    )
    schema_selector_issue_rate = _ratio_or_zero(schema_selector_issue_count, payload_count)
    template_noise_over_policy_rate = _ratio_or_zero(
        _int_profile_value(quality_trend.get("template_noise_over_policy_count")),
        payload_count,
    )
    duplicate_signature_skip_rate = _ratio_or_zero(
        _int_profile_value(quality_trend.get("duplicate_signature_skipped_count")),
        payload_count,
    )
    _append_rate_alert(
        alerts,
        alert_name="rejected_payload_rate_high",
        observed_value=rejected_rate,
        warning_threshold=float(thresholds["warning_rejected_payload_rate"]),
        critical_threshold=float(thresholds["critical_rejected_payload_rate"]),
        higher_is_worse=True,
        recommended_action="review_payload_size_schema_and_storage_policy",
    )
    _append_rate_alert(
        alerts,
        alert_name="stored_payload_rate_low",
        observed_value=stored_rate,
        warning_threshold=float(thresholds["warning_stored_payload_rate_floor"]),
        critical_threshold=float(thresholds["critical_stored_payload_rate_floor"]),
        higher_is_worse=False,
        recommended_action="inspect_recent_skipped_and_rejected_payloads",
    )
    _append_rate_alert(
        alerts,
        alert_name="schema_selector_issue_rate_high",
        observed_value=schema_selector_issue_rate,
        warning_threshold=float(thresholds["warning_schema_selector_issue_rate"]),
        critical_threshold=float(thresholds["critical_schema_selector_issue_rate"]),
        higher_is_worse=True,
        recommended_action="review_schema_selector_versions_and_repair_candidate",
    )
    _append_rate_alert(
        alerts,
        alert_name="template_noise_over_policy_rate_high",
        observed_value=template_noise_over_policy_rate,
        warning_threshold=float(thresholds["warning_template_noise_over_policy_rate"]),
        critical_threshold=float(thresholds["critical_template_noise_over_policy_rate"]),
        higher_is_worse=True,
        recommended_action="tighten_payload_extraction_or_template_noise_policy",
    )
    _append_rate_alert(
        alerts,
        alert_name="duplicate_signature_skip_rate_high",
        observed_value=duplicate_signature_skip_rate,
        warning_threshold=float(thresholds["warning_duplicate_signature_skip_rate"]),
        critical_threshold=1.0,
        higher_is_worse=True,
        recommended_action="review_near_duplicate_storage_policy",
    )
    return alerts


def _payload_quality_runbook_actions(alert_profile: dict[str, object]) -> list[dict[str, object]]:
    alerts = alert_profile.get("alerts")
    if not isinstance(alerts, list):
        alerts = []
    actions: list[dict[str, object]] = []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        alert_name = _low_cardinality_value(alert.get("alert_name"), fallback="unknown")
        recommended_action = _low_cardinality_value(alert.get("recommended_action"), fallback="review_payload_quality")
        actions.append(
            {
                "profile": "generated-site-crawler-payload-quality-runbook-action-v1",
                "alert_name": alert_name,
                "severity": _low_cardinality_value(alert.get("severity"), fallback="unknown"),
                "recommended_action": recommended_action,
                "operator_steps": _payload_quality_operator_steps(recommended_action),
                "related_api": [
                    "GET /api/generated-scripts/site-crawlers/payload-quality-trend-profile",
                    "GET /api/generated-scripts/site-crawlers/payload-quality-alert-profile",
                    "GET /api/generated-scripts/site-crawlers/payload-selector-drift-repair-profile",
                ],
                "automation_boundary": {
                    "manual_review_required": True,
                    "writes_payload_rows": False,
                    "runs_selector_repair": False,
                    "changes_storage_policy": False,
                },
            }
        )
    if actions:
        return actions
    return [
        {
            "profile": "generated-site-crawler-payload-quality-runbook-action-v1",
            "alert_name": "payload_quality_status_ok",
            "severity": "info",
            "recommended_action": "continue_monitoring_payload_quality",
            "operator_steps": _payload_quality_operator_steps("continue_monitoring_payload_quality"),
            "related_api": [
                "GET /api/generated-scripts/site-crawlers/payload-quality-trend-profile",
                "GET /api/generated-scripts/site-crawlers/payload-quality-alert-profile",
            ],
            "automation_boundary": {
                "manual_review_required": False,
                "writes_payload_rows": False,
                "runs_selector_repair": False,
                "changes_storage_policy": False,
            },
        }
    ]


def _payload_quality_operator_steps(recommended_action: str) -> list[str]:
    steps_by_action = {
        "collect_more_payload_ledger_rows": [
            "increase_payload_quality_sample_window",
            "confirm_recent_payload_writer_activity",
            "recheck_payload_quality_alert_profile",
        ],
        "review_payload_size_schema_and_storage_policy": [
            "inspect_rejected_decision_reason_counts",
            "compare_storage_policy_size_and_template_noise_thresholds",
            "review_schema_selector_compatibility_profile",
        ],
        "inspect_recent_skipped_and_rejected_payloads": [
            "inspect_payload_quality_trend_profile",
            "compare_stored_skipped_rejected_rates_by_run",
            "review_payload_storage_pressure_profile",
        ],
        "review_schema_selector_versions_and_repair_candidate": [
            "check_schema_selector_compatibility_profile",
            "run_payload_selector_drift_repair_profile",
            "prepare_selector_repair_request_if_review_confirms_drift",
        ],
        "tighten_payload_extraction_or_template_noise_policy": [
            "inspect_template_noise_over_policy_rate",
            "review_useful_payload_extraction_policy",
            "run_selector_drift_repair_profile_before_changing_policy",
        ],
        "review_near_duplicate_storage_policy": [
            "inspect_duplicate_signature_skip_rate",
            "review_near_duplicate_storage_policy_flags",
            "sample_similarity_verification_profiles_before_policy_change",
        ],
        "continue_monitoring_payload_quality": [
            "keep_monitoring_payload_quality_alert_profile",
            "record_no_manual_action_required",
        ],
    }
    return steps_by_action.get(
        recommended_action,
        [
            "inspect_payload_quality_alert_profile",
            "review_recent_payload_quality_trend",
            "escalate_to_manual_crawler_review_if_unexplained",
        ],
    )


def _payload_quality_prometheus_metrics_text(runbook_profile: dict[str, object]) -> str:
    status = _low_cardinality_value(runbook_profile.get("runbook_status"), fallback="unknown")
    status_code = {
        "ok": 0,
        "insufficient_evidence": 1,
        "warning": 2,
        "critical": 3,
    }.get(status, -1)
    sampled_count = _int_profile_value(runbook_profile.get("sampled_payload_count"))
    action_count = _int_profile_value(runbook_profile.get("recommended_action_count"))
    alert_counts = runbook_profile.get("alert_counts")
    if not isinstance(alert_counts, dict):
        alert_counts = {}
    action_counts = runbook_profile.get("action_counts")
    if not isinstance(action_counts, dict):
        action_counts = {}
    lines = [
        "# HELP webarchiver_generated_site_crawler_payload_quality_runbook_status Payload quality runbook status code: ok=0 insufficient_evidence=1 warning=2 critical=3 unknown=-1.",
        "# TYPE webarchiver_generated_site_crawler_payload_quality_runbook_status gauge",
        f'webarchiver_generated_site_crawler_payload_quality_runbook_status{{status="{status}"}} {status_code}',
        "# HELP webarchiver_generated_site_crawler_payload_quality_sampled_payload_count Bounded sampled payload count used by payload quality alert profile.",
        "# TYPE webarchiver_generated_site_crawler_payload_quality_sampled_payload_count gauge",
        f"webarchiver_generated_site_crawler_payload_quality_sampled_payload_count {sampled_count}",
        "# HELP webarchiver_generated_site_crawler_payload_quality_recommended_action_count Recommended operator action count from runbook profile.",
        "# TYPE webarchiver_generated_site_crawler_payload_quality_recommended_action_count gauge",
        f"webarchiver_generated_site_crawler_payload_quality_recommended_action_count {action_count}",
        "# HELP webarchiver_generated_site_crawler_payload_quality_alert_count Alert count by low-cardinality severity.",
        "# TYPE webarchiver_generated_site_crawler_payload_quality_alert_count gauge",
    ]
    for severity, count in sorted(alert_counts.items()):
        label = _low_cardinality_value(severity, fallback="unknown")
        lines.append(
            f'webarchiver_generated_site_crawler_payload_quality_alert_count{{severity="{label}"}} '
            f"{_int_profile_value(count)}"
        )
    lines.extend(
        [
            "# HELP webarchiver_generated_site_crawler_payload_quality_runbook_action_count Runbook action count by low-cardinality severity.",
            "# TYPE webarchiver_generated_site_crawler_payload_quality_runbook_action_count gauge",
        ]
    )
    for severity, count in sorted(action_counts.items()):
        label = _low_cardinality_value(severity, fallback="unknown")
        lines.append(
            f'webarchiver_generated_site_crawler_payload_quality_runbook_action_count{{severity="{label}"}} '
            f"{_int_profile_value(count)}"
        )
    return "\n".join(lines) + "\n"


def _payload_quality_prometheus_alert_rules_text() -> str:
    return "\n".join(
        [
            "groups:",
            "- name: webarchiver-generated-site-crawler-payload-quality",
            "  rules:",
            "  - alert: WebarchiverGeneratedSiteCrawlerPayloadQualityCritical",
            "    expr: webarchiver_generated_site_crawler_payload_quality_runbook_status{status=\"critical\"} >= 3",
            "    for: 10m",
            "    labels:",
            "      severity: critical",
            "      service: webarchiver",
            "      component: generated_site_crawler_payload_quality",
            "    annotations:",
            "      summary: Generated site crawler useful payload quality is critical",
            "      runbook: GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
            "  - alert: WebarchiverGeneratedSiteCrawlerPayloadQualityWarning",
            "    expr: webarchiver_generated_site_crawler_payload_quality_runbook_status{status=\"warning\"} >= 2",
            "    for: 30m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      component: generated_site_crawler_payload_quality",
            "    annotations:",
            "      summary: Generated site crawler useful payload quality needs review",
            "      runbook: GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
            "  - alert: WebarchiverGeneratedSiteCrawlerPayloadQualityInsufficientEvidence",
            "    expr: webarchiver_generated_site_crawler_payload_quality_runbook_status{status=\"insufficient_evidence\"} >= 1",
            "    for: 2h",
            "    labels:",
            "      severity: info",
            "      service: webarchiver",
            "      component: generated_site_crawler_payload_quality",
            "    annotations:",
            "      summary: Generated site crawler payload quality sample is below minimum evidence",
            "      runbook: GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
            "  - alert: WebarchiverGeneratedSiteCrawlerPayloadQualityActionBacklog",
            "    expr: webarchiver_generated_site_crawler_payload_quality_recommended_action_count > 0",
            "    for: 1h",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      component: generated_site_crawler_payload_quality",
            "    annotations:",
            "      summary: Generated site crawler payload quality runbook has recommended actions",
            "      runbook: GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
            "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
        ]
    ) + "\n"


def _payload_quality_webhook_payload(runbook_profile: dict[str, object], *, min_status: str) -> dict[str, object]:
    threshold = _payload_quality_alert_status_rank(_low_cardinality_value(min_status, fallback="warning"))
    status = _low_cardinality_value(runbook_profile.get("runbook_status"), fallback="unknown")
    status_rank = _payload_quality_alert_status_rank(status)
    recommended_actions = runbook_profile.get("recommended_actions")
    if not isinstance(recommended_actions, list):
        recommended_actions = []
    compact_actions: list[dict[str, object]] = []
    for action in recommended_actions[:10]:
        if not isinstance(action, dict):
            continue
        compact_actions.append(
            {
                "alert_name": _low_cardinality_value(action.get("alert_name"), fallback="unknown"),
                "severity": _low_cardinality_value(action.get("severity"), fallback="unknown"),
                "recommended_action": _low_cardinality_value(
                    action.get("recommended_action"),
                    fallback="review_payload_quality",
                ),
                "operator_steps": [
                    _low_cardinality_value(step, fallback="review_payload_quality")
                    for step in action.get("operator_steps", [])
                    if isinstance(step, str)
                ][:5],
            }
        )
    return {
        "profile": "generated-site-crawler-payload-quality-webhook-payload-v1",
        "alert_status": status,
        "min_status": _low_cardinality_value(min_status, fallback="warning"),
        "delivery_recommended": status_rank >= threshold and status_rank > 0,
        "sampled_payload_count": _int_profile_value(runbook_profile.get("sampled_payload_count")),
        "recommended_action_count": _int_profile_value(runbook_profile.get("recommended_action_count")),
        "alert_counts": runbook_profile.get("alert_counts") if isinstance(runbook_profile.get("alert_counts"), dict) else {},
        "action_counts": runbook_profile.get("action_counts") if isinstance(runbook_profile.get("action_counts"), dict) else {},
        "recommended_actions": compact_actions,
        "runbook": "GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile",
        "metrics": "GET /api/generated-scripts/site-crawlers/payload-quality-prometheus-metrics",
        "raw_payload_material_included": False,
        "payload_storage_key_included": False,
        "raw_url_included": False,
        "notification_delivery_performed": False,
    }


def _payload_quality_alert_status_rank(status: str) -> int:
    return {
        "ok": 0,
        "insufficient_evidence": 1,
        "warning": 2,
        "critical": 3,
    }.get(status, 2)


def _optional_plain_hash_prefix(value: object, *, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    prefix = _plain_hash_prefix(value)
    if prefix is None:
        raise ValueError(f"{field_name} must be a 16 character hex hash prefix")
    return prefix


def _payload_quality_alert_notification_key(
    *,
    target_key: str,
    min_status: str,
    alert_status: str,
    action_count: int,
    now: datetime,
) -> str:
    bucket_at = now
    if bucket_at.tzinfo is not None:
        bucket_at = bucket_at.astimezone(UTC)
    bucket_text = bucket_at.replace(minute=0, second=0, microsecond=0).isoformat()
    digest = hashlib.sha256(
        json.dumps(
            {
                "target_key": target_key,
                "min_status": min_status,
                "alert_status": alert_status,
                "action_count": action_count,
                "hour_bucket": bucket_text,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:32]
    return f"payload-quality-alert:{digest}"


def _removed_payload_quality_alert_notification_queue_profile(
    *,
    limit: int,
    target_key: str | None,
    now: datetime,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_QUEUE_PROFILE,
        "source": "generated_site_crawler_payload_quality_webhook_payload_profile",
        "queue_table": None,
        "removed_table": "generated_site_crawler_payload_quality_alert_notifications",
        "removed_queue_table_query": False,
        "queue_status": "skipped_removed_queue",
        "as_of": now.isoformat(),
        "limit": limit,
        "target_key_filter": target_key,
        "notification_count": 0,
        "notification_truncated": False,
        "status_counts": {"skipped_removed_queue": 1},
        "alert_status_counts": {},
        "error_kind_counts": {},
        "http_status_counts": {},
        "delivery_summary": {
            "pending_due_count": 0,
            "pending_delayed_count": 0,
            "retry_pending_count": 0,
            "claimed_active_count": 0,
            "claimed_expired_count": 0,
            "sent_count": 0,
            "failed_count": 0,
            "oldest_due_age_seconds": None,
            "oldest_expired_claim_age_seconds": None,
        },
        "notifications": [],
        "profile_policy": {
            "metadata_only_notification_queue_sample": True,
            "bounded_lag_summary": True,
            "removed_queue_table_query": False,
            "reads_payload_body": False,
            "returns_payload_storage_key": False,
            "returns_webhook_url": False,
            "returns_claim_token": False,
            "sends_notifications": False,
        },
        "limitations": [
            "payload_quality_alert_notification_queue_removed",
            "no_persisted_notification_queue_rows",
            "metadata_only_notification_queue_sample",
            "metadata_only_notification_lag_summary",
            "raw_webhook_urls_not_returned",
            "claim_tokens_not_returned",
            "not_notification_delivery",
            "not_secret_manager",
            "not_on_call_rotation",
            "not_auto_repair_controller",
            "not_payload_body_reader",
            "payload_storage_key_not_returned",
            "raw_urls_not_returned",
        ],
    }


def _payload_quality_alert_notification_enqueue_response(
    *,
    enqueue_result: str,
    row: GeneratedSiteCrawlerPayloadQualityAlertNotification | None,
    target_key: str,
    target_endpoint_hash_prefix: str | None,
    payload: dict[str, object],
) -> dict[str, object]:
    notification_key = _optional_text(getattr(row, "notification_key", None), field_name="notification_key", max_length=96)
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_ENQUEUE_PROFILE,
        "source": "generated_site_crawler_payload_quality_webhook_payload_profile",
        "enqueue_result": enqueue_result,
        "enqueued_notification_count": 1 if enqueue_result == "enqueued" else 0,
        "notification_id": getattr(row, "id", None) if row is not None else None,
        "notification_key_hash_prefix": _stable_hash_prefix(notification_key) if notification_key else None,
        "target_key": target_key,
        "target_endpoint_hash_prefix": target_endpoint_hash_prefix,
        "notification_required": bool(payload.get("delivery_recommended")),
        "alert_status": payload.get("alert_status"),
        "min_status": payload.get("min_status"),
        "payload_profile": payload.get("profile"),
        "execution_policy": {
            "durable_notification_queue": True,
            "delivery_ledger": True,
            "webhook_url_persisted": False,
            "webhook_url_required_at_delivery_time": True,
            "notification_delivery": False,
            "payload_bytes_read": False,
            "auto_remediation": False,
        },
        "limitations": [
            "payload_quality_alert_notification_enqueue",
            "low_cardinality_notification_payload",
            "webhook_url_hash_only_persisted",
            "webhook_url_required_at_delivery_time",
            "not_raw_webhook_url_store",
            "not_webhook_sender",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_notification_delivery",
            "not_auto_repair_controller",
            "raw_urls_not_returned",
            "payload_storage_key_not_returned",
        ],
    }


def _payload_quality_alert_notification_claim_response(
    *,
    row: GeneratedSiteCrawlerPayloadQualityAlertNotification | None,
    claim_next_result: str,
    worker_id: str,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    lease_expires_at: datetime,
    visibility_timeout_seconds: int,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_QUALITY_ALERT_NOTIFICATION_CLAIM_NEXT_PROFILE,
        "source": "generated_site_crawler_payload_quality_alert_notifications",
        "claim_next_result": claim_next_result,
        "notification": _serialize_payload_quality_alert_notification(row) if row is not None else None,
        "claim_token": claim_token,
        "claim_token_returned_once": claim_token is not None,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "claimed_at": claimed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "payload": getattr(row, "payload_json", None) if row is not None else None,
        "execution_policy": {
            "notification_claim_next": True,
            "raw_claim_token_persisted": False,
            "raw_claim_token_returned_once": claim_token is not None,
            "raw_webhook_url_required": False,
            "raw_webhook_url_returned": False,
            "notification_delivery_performed": False,
            "payload_bytes_read": False,
        },
        "limitations": [
            "payload_quality_alert_notification_claim_next",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "external_notification_delivery_worker_handoff_only",
            "not_webhook_sender",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation",
            "not_auto_repair_controller",
            "raw_webhook_urls_not_returned",
            "payload_storage_key_not_returned",
            "raw_urls_not_returned",
        ],
    }


def _serialize_payload_quality_alert_notification(
    row: GeneratedSiteCrawlerPayloadQualityAlertNotification,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-payload-quality-alert-notification-row-v1",
        "notification_id": getattr(row, "id", None),
        "notification_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "notification_key", ""))),
        "target_key": _optional_text(getattr(row, "target_key", None), field_name="target_key", max_length=96),
        "target_endpoint_hash_prefix": _optional_text(
            getattr(row, "target_endpoint_hash_prefix", None),
            field_name="target_endpoint_hash_prefix",
            max_length=16,
        ),
        "notification_kind": _optional_text(
            getattr(row, "notification_kind", None),
            field_name="notification_kind",
            max_length=64,
        ),
        "status": _optional_text(getattr(row, "status", None), field_name="status", max_length=32),
        "min_status": _optional_text(getattr(row, "min_status", None), field_name="min_status", max_length=16),
        "alert_status": _optional_text(getattr(row, "alert_status", None), field_name="alert_status", max_length=16),
        "attempt_count": _int_profile_value(getattr(row, "attempt_count", 0)),
        "max_attempts": _int_profile_value(getattr(row, "max_attempts", 0)),
        "next_attempt_at": getattr(row, "next_attempt_at", None).isoformat()
        if getattr(row, "next_attempt_at", None) is not None
        else None,
        "last_error_kind": _optional_text(
            getattr(row, "last_error_kind", None),
            field_name="last_error_kind",
            max_length=120,
        ),
        "claimed_by_hash_prefix": _optional_text(
            getattr(row, "claimed_by_hash_prefix", None),
            field_name="claimed_by_hash_prefix",
            max_length=16,
        ),
        "claim_token_hash_prefix": _optional_text(
            getattr(row, "claim_token_hash_prefix", None),
            field_name="claim_token_hash_prefix",
            max_length=16,
        ),
        "claimed_at": getattr(row, "claimed_at", None).isoformat()
        if getattr(row, "claimed_at", None) is not None
        else None,
        "lease_expires_at": getattr(row, "lease_expires_at", None).isoformat()
        if getattr(row, "lease_expires_at", None) is not None
        else None,
        "payload_profile": (getattr(row, "payload_json", {}) or {}).get("profile")
        if isinstance(getattr(row, "payload_json", None), dict)
        else None,
        "raw_webhook_url_returned": False,
        "payload_storage_key_returned": False,
    }


def _append_rate_alert(
    alerts: list[dict[str, object]],
    *,
    alert_name: str,
    observed_value: float,
    warning_threshold: float,
    critical_threshold: float,
    higher_is_worse: bool,
    recommended_action: str,
) -> None:
    severity: str | None = None
    threshold = warning_threshold
    if higher_is_worse:
        if observed_value >= critical_threshold:
            severity = "critical"
            threshold = critical_threshold
        elif observed_value >= warning_threshold:
            severity = "warning"
    else:
        if observed_value <= critical_threshold:
            severity = "critical"
            threshold = critical_threshold
        elif observed_value <= warning_threshold:
            severity = "warning"
    if severity is None:
        return
    alerts.append(
        {
            "alert_name": alert_name,
            "severity": severity,
            "observed_value": observed_value,
            "threshold": threshold,
            "recommended_action": recommended_action,
        }
    )


def _selector_drift_quality_summary(
    rows: list[GeneratedSiteCrawlerPayload],
    *,
    crawler: GeneratedSiteCrawler | None,
) -> dict[str, object]:
    expected_schema_version = _expected_schema_version(crawler)
    expected_selector_version = _expected_selector_version(crawler)
    max_template_noise_ratio = _expected_template_noise_ratio(crawler)
    bucket = _new_payload_quality_bucket("selector_drift_sample")
    payloads_with_field_evidence_count = 0
    field_evidence_count = 0
    for row in rows:
        fields = _payload_minimized_field_evidence_rows(row)
        if fields:
            payloads_with_field_evidence_count += 1
            field_evidence_count += len(fields)
        _add_payload_quality_observation(
            bucket,
            row,
            expected_schema_version=expected_schema_version,
            expected_selector_version=expected_selector_version,
            max_template_noise_ratio=max_template_noise_ratio,
        )
    profile = _finalize_payload_quality_bucket(bucket)
    profile["payloads_with_field_evidence_count"] = payloads_with_field_evidence_count
    profile["field_evidence_count"] = field_evidence_count
    profile["field_evidence_payload_rate"] = _ratio_or_zero(payloads_with_field_evidence_count, len(rows))
    return profile


def _selector_drift_field_profiles(
    rows: list[GeneratedSiteCrawlerPayload],
    *,
    expected_fields: list[dict[str, str]],
    missing_rate_threshold: float,
) -> list[dict[str, object]]:
    expected_profiles: list[dict[str, object]] = []
    payload_field_sets = [
        {str(field.get("field_name_hash_prefix")): field for field in _payload_minimized_field_evidence_rows(row)}
        for row in rows
    ]
    observed_payload_count = len(payload_field_sets)
    for field in expected_fields:
        field_name = field["name"]
        field_hash = _stable_hash_prefix(field_name)
        selector = field.get("selector") or ""
        present_count = 0
        non_empty_count = 0
        missing_count = 0
        low_confidence_count = 0
        value_length_bucket_counts: dict[str, int] = {}
        for field_set in payload_field_sets:
            observed = field_set.get(field_hash)
            if observed is None:
                missing_count += 1
                continue
            if observed.get("present") is True:
                present_count += 1
            else:
                missing_count += 1
            if observed.get("non_empty") is True:
                non_empty_count += 1
            confidence_bucket = _low_cardinality_value(observed.get("confidence_bucket"), fallback="unknown")
            if confidence_bucket in {"low", "medium", "unknown"}:
                low_confidence_count += 1
            _increment_count(
                value_length_bucket_counts,
                _low_cardinality_value(observed.get("value_length_bucket"), fallback="unknown"),
            )
        missing_rate = _ratio_or_zero(missing_count, observed_payload_count)
        repair_candidate = observed_payload_count > 0 and missing_rate >= missing_rate_threshold
        expected_profiles.append(
            {
                "field_name": _compact_field_name(field_name),
                "field_name_hash_prefix": field_hash,
                "selector_hash_prefix": _stable_hash_prefix(selector) if selector else None,
                "observed_payload_count": observed_payload_count,
                "present_count": present_count,
                "non_empty_count": non_empty_count,
                "missing_count": missing_count,
                "missing_rate": missing_rate,
                "low_confidence_count": low_confidence_count,
                "value_length_bucket_counts": dict(sorted(value_length_bucket_counts.items())),
                "repair_candidate": repair_candidate,
                "severity": "critical" if missing_rate >= 0.8 and repair_candidate else "warning" if repair_candidate else "ok",
            }
        )
    return expected_profiles


def _selector_drift_repair_candidate(field_profile: dict[str, object]) -> dict[str, object]:
    return {
        "candidate_type": "selector_repair_review",
        "severity": field_profile.get("severity"),
        "field_name": field_profile.get("field_name"),
        "field_name_hash_prefix": field_profile.get("field_name_hash_prefix"),
        "selector_hash_prefix": field_profile.get("selector_hash_prefix"),
        "observed_payload_count": field_profile.get("observed_payload_count"),
        "missing_rate": field_profile.get("missing_rate"),
        "recommended_action": "review_selector_against_recent_captures_and_trial_repair",
        "writes_repair_request": False,
        "updates_selector": False,
    }


def _selector_repair_policy_decision(drift_status: str) -> dict[str, object]:
    if drift_status == "insufficient_payload_evidence":
        return {
            "decision": "collect_more_payload_evidence",
            "repair_request_allowed": False,
            "selector_update_allowed": False,
            "required_next_gate": "payload_evidence_threshold",
        }
    if drift_status == "missing_field_schema":
        return {
            "decision": "schema_review_required",
            "repair_request_allowed": False,
            "selector_update_allowed": False,
            "required_next_gate": "field_schema_definition",
        }
    if drift_status in {"selector_repair_review_recommended", "selector_repair_review_critical"}:
        return {
            "decision": "repair_request_allowed_trial_required",
            "repair_request_allowed": True,
            "selector_update_allowed": False,
            "required_next_gate": "candidate_selector_trial",
        }
    if drift_status == "selector_drift_not_observed":
        return {
            "decision": "no_selector_repair_needed",
            "repair_request_allowed": False,
            "selector_update_allowed": False,
            "required_next_gate": None,
        }
    return {
        "decision": "manual_review_required",
        "repair_request_allowed": False,
        "selector_update_allowed": False,
        "required_next_gate": "operator_review",
    }


def _selector_repair_permission_matrix() -> list[dict[str, object]]:
    return [
        {
            "drift_condition": "insufficient_payload_evidence",
            "allowed_next_step": "collect_more_payload_ledger_rows",
            "may_enqueue_repair_request": False,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
        {
            "drift_condition": "missing_field_schema",
            "allowed_next_step": "define_or_review_field_schema",
            "may_enqueue_repair_request": False,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
        {
            "drift_condition": "selector_repair_review_recommended",
            "allowed_next_step": "enqueue_selector_drift_repair_request",
            "may_enqueue_repair_request": True,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
        {
            "drift_condition": "selector_repair_review_critical",
            "allowed_next_step": "enqueue_selector_drift_repair_request_with_priority_review",
            "may_enqueue_repair_request": True,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
        {
            "drift_condition": "candidate_selector_trial_passed",
            "allowed_next_step": "human_approval_for_selector_update_proposal",
            "may_enqueue_repair_request": False,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
        {
            "drift_condition": "verified_patch_artifact_and_holdout_ready",
            "allowed_next_step": "explicit_apply_controller_or_promotion_review",
            "may_enqueue_repair_request": False,
            "candidate_trial_required": True,
            "human_approval_required": True,
            "automatic_selector_update_allowed": False,
        },
    ]


def _site_crawler_selector_drift_repair_run_key(
    *,
    crawler_id: int,
    generated_run_id: int | None,
    expected_schema_version: object,
    expected_selector_version: object,
    field_name_hash_prefix: object,
    selector_hash_prefix: object,
) -> str:
    schema_version = _low_cardinality_value(expected_schema_version, fallback="schema-missing")
    selector_version = _low_cardinality_value(expected_selector_version, fallback="selector-missing")
    field_hash = _plain_hash_prefix(str(field_name_hash_prefix)) or _stable_hash_prefix("field-missing")
    selector_hash = _plain_hash_prefix(str(selector_hash_prefix)) or _stable_hash_prefix("selector-missing")
    run_part = f"run-{generated_run_id}" if generated_run_id is not None else "run-missing"
    return (
        "generated-site-crawler-selector-drift-repair:"
        f"crawler-{crawler_id}:{run_part}:schema-{schema_version}:selector-{selector_version}:"
        f"field-{field_hash}:selector-hash-{selector_hash}"
    )


def _site_crawler_selector_drift_repair_request_json(
    *,
    crawler: GeneratedSiteCrawler,
    profile: dict[str, object],
    candidate: dict[str, object],
    run_key: str,
    requested_at: datetime,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-drift-repair-request-v1",
        "run_key_hash_prefix": _stable_hash_prefix(run_key),
        "requested_at": requested_at.isoformat(),
        "crawler": {
            "id": getattr(crawler, "id", None),
            "script_id": getattr(crawler, "script_id", None),
            "latest_run_id": getattr(crawler, "latest_run_id", None),
            "deployment_status": getattr(crawler, "deployment_status", None),
            "review_status": getattr(crawler, "review_status", None),
        },
        "drift_evidence": {
            "source_profile": profile.get("profile"),
            "drift_status": profile.get("drift_status"),
            "sampled_payload_count": profile.get("sampled_payload_count"),
            "expected_schema_version": profile.get("expected_schema_version"),
            "expected_selector_version": profile.get("expected_selector_version"),
            "field_missing_rate_threshold": profile.get("field_missing_rate_threshold"),
            "findings": _low_cardinality_list(profile.get("findings")),
        },
        "repair_candidate": {
            "candidate_type": candidate.get("candidate_type"),
            "severity": candidate.get("severity"),
            "field_name": _low_cardinality_value(candidate.get("field_name"), fallback="unknown"),
            "field_name_hash_prefix": _plain_hash_prefix(str(candidate.get("field_name_hash_prefix"))),
            "selector_hash_prefix": _plain_hash_prefix(str(candidate.get("selector_hash_prefix"))),
            "observed_payload_count": _optional_non_negative_row_int(candidate.get("observed_payload_count")),
            "missing_rate": _optional_row_ratio(candidate.get("missing_rate")),
            "recommended_action": candidate.get("recommended_action"),
        },
        "execution_policy": {
            "automation_kind": "repair",
            "launches_repair": False,
            "updates_selectors": False,
            "auto_promotes_script": False,
            "raw_selectors_returned": False,
            "raw_field_values_returned": False,
        },
    }


def _serialize_selector_drift_repair_request(
    row: GeneratedCrawlerAutomationRequest,
    *,
    request_status: str,
    candidate: dict[str, object],
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "request_status": request_status,
        "automation_kind": getattr(row, "automation_kind", None),
        "automation_status": getattr(row, "automation_status", None),
        "trigger": getattr(row, "trigger", None),
        "script_id": getattr(row, "script_id", None),
        "latest_run_id": getattr(row, "latest_run_id", None),
        "field_name": _low_cardinality_value(candidate.get("field_name"), fallback="unknown"),
        "field_name_hash_prefix": _plain_hash_prefix(str(candidate.get("field_name_hash_prefix"))),
        "selector_hash_prefix": _plain_hash_prefix(str(candidate.get("selector_hash_prefix"))),
        "missing_rate": _optional_row_ratio(candidate.get("missing_rate")),
        "run_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "run_key", ""))),
        "run_key_returned": False,
        "request_json_returned": False,
    }


def _selector_drift_repair_plan_from_request(row: GeneratedCrawlerAutomationRequest) -> dict[str, object]:
    request_json = getattr(row, "request_json", None)
    if not isinstance(request_json, dict):
        request_json = {}
    crawler = request_json.get("crawler") if isinstance(request_json.get("crawler"), dict) else {}
    drift_evidence = request_json.get("drift_evidence") if isinstance(request_json.get("drift_evidence"), dict) else {}
    candidate = request_json.get("repair_candidate") if isinstance(request_json.get("repair_candidate"), dict) else {}
    return {
        "profile": "generated-site-crawler-selector-drift-repair-plan-v1",
        "request_id": getattr(row, "id", None),
        "site_crawler_id": crawler.get("id"),
        "script_id": getattr(row, "script_id", None),
        "latest_run_id": getattr(row, "latest_run_id", None),
        "drift_status": drift_evidence.get("drift_status"),
        "sampled_payload_count": drift_evidence.get("sampled_payload_count"),
        "expected_schema_version": drift_evidence.get("expected_schema_version"),
        "expected_selector_version": drift_evidence.get("expected_selector_version"),
        "field_name": _low_cardinality_value(candidate.get("field_name"), fallback="unknown"),
        "field_name_hash_prefix": _plain_hash_prefix(str(candidate.get("field_name_hash_prefix"))),
        "selector_hash_prefix": _plain_hash_prefix(str(candidate.get("selector_hash_prefix"))),
        "missing_rate": _optional_row_ratio(candidate.get("missing_rate")),
        "recommended_next_step": "run_generated_spec_repair_trial_before_selector_update",
        "repair_input": {
            "candidate_type": "selector_drift",
            "field_name_hash_prefix": _plain_hash_prefix(str(candidate.get("field_name_hash_prefix"))),
            "selector_hash_prefix": _plain_hash_prefix(str(candidate.get("selector_hash_prefix"))),
            "expected_schema_version": drift_evidence.get("expected_schema_version"),
            "expected_selector_version": drift_evidence.get("expected_selector_version"),
            "findings": _low_cardinality_list(drift_evidence.get("findings")),
        },
        "execution_policy": {
            "plan_only": True,
            "llm_called": False,
            "selector_trial_started": False,
            "updates_selectors": False,
            "auto_promotes_script": False,
            "raw_selectors_returned": False,
            "raw_field_values_returned": False,
        },
    }


def _selector_drift_repair_process_response(
    *,
    row: GeneratedCrawlerAutomationRequest | None,
    process_result: str,
    worker_id: str,
    processed_at: datetime,
    repair_plan: dict[str, object] | None,
    claim_token_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-drift-repair-request-process-claimed-v1",
        "source": "generated_crawler_automation_requests",
        "process_result": process_result,
        "request_id": getattr(row, "id", None) if row is not None else None,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "processed_at": processed_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": _serialize_selector_drift_repair_process_request(row) if row is not None else None,
        "repair_plan": repair_plan,
        "execution_policy": {
            "claim_token_required": True,
            "claim_token_hash_only_verified": process_result not in {"not_found", "worker_mismatch", "claim_token_mismatch", "lease_expired"},
            "plan_only": repair_plan is not None,
            "llm_called": False,
            "updates_selectors": False,
            "auto_promotes_script": False,
            "raw_selectors_returned": False,
            "raw_field_values_returned": False,
        },
        "limitations": [
            "selector_drift_repair_request_process_claimed",
            "plan_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_llm_call",
            "not_selector_trial",
            "not_selector_update",
            "not_auto_script_promotion",
            "not_rollback_controller",
            "request_json_not_returned",
            "raw_selectors_not_returned",
            "raw_field_values_not_returned",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _selector_drift_expected_field_by_hash(
    expected_fields: list[dict[str, str]],
    *,
    field_name_hash_prefix: str | None,
) -> dict[str, str] | None:
    if field_name_hash_prefix is None:
        return None
    for field in expected_fields:
        if _stable_hash_prefix(field.get("name", "")) == field_name_hash_prefix:
            return field
    return None


def _selector_drift_repair_trial_evidence(
    rows: list[GeneratedSiteCrawlerPayload],
    *,
    field_name_hash_prefix: str | None,
) -> dict[str, object]:
    observed_payload_count = 0
    field_evidence_payload_count = 0
    present_count = 0
    non_empty_count = 0
    missing_count = 0
    empty_count = 0
    low_confidence_count = 0
    value_length_bucket_counts: dict[str, int] = {}
    evidence_source_counts: dict[str, int] = {}
    source_capture_observed_count = 0
    if field_name_hash_prefix is None:
        return {
            "observed_payload_count": 0,
            "field_evidence_payload_count": 0,
            "present_count": 0,
            "non_empty_count": 0,
            "missing_count": 0,
            "empty_count": 0,
            "low_confidence_count": 0,
            "selector_success_rate": 0.0,
            "missing_rate": 0.0,
            "source_capture_observed_count": 0,
            "value_length_bucket_counts": {},
            "evidence_source_counts": {},
        }
    for row in rows:
        observed_payload_count += 1
        if getattr(row, "source_capture_kind", None) is not None and getattr(row, "source_capture_id", None) is not None:
            source_capture_observed_count += 1
        fields = _payload_minimized_field_evidence_rows(row)
        if fields:
            field_evidence_payload_count += 1
        field = next(
            (
                item
                for item in fields
                if str(item.get("field_name_hash_prefix") or "") == field_name_hash_prefix
            ),
            None,
        )
        if field is None:
            missing_count += 1
            continue
        if field.get("present") is True:
            present_count += 1
        else:
            missing_count += 1
        if field.get("non_empty") is True:
            non_empty_count += 1
        elif field.get("present") is True:
            empty_count += 1
        confidence_bucket = _low_cardinality_value(field.get("confidence_bucket"), fallback="unknown")
        if confidence_bucket in {"low", "medium", "unknown"}:
            low_confidence_count += 1
        _increment_count(
            value_length_bucket_counts,
            _low_cardinality_value(field.get("value_length_bucket"), fallback="unknown"),
        )
        _increment_count(
            evidence_source_counts,
            _low_cardinality_value(field.get("evidence_source_bucket"), fallback="unknown"),
        )
    return {
        "observed_payload_count": observed_payload_count,
        "field_evidence_payload_count": field_evidence_payload_count,
        "present_count": present_count,
        "non_empty_count": non_empty_count,
        "missing_count": missing_count,
        "empty_count": empty_count,
        "low_confidence_count": low_confidence_count,
        "selector_success_rate": _ratio_or_zero(non_empty_count, observed_payload_count),
        "missing_rate": _ratio_or_zero(missing_count, observed_payload_count),
        "source_capture_observed_count": source_capture_observed_count,
        "value_length_bucket_counts": dict(sorted(value_length_bucket_counts.items())),
        "evidence_source_counts": dict(sorted(evidence_source_counts.items())),
    }


def _selector_drift_candidate_selectors(
    *,
    field_name: str,
    current_selector: object,
    limit: int,
) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []

    def add(selector: object, strategy: str) -> None:
        if not isinstance(selector, str) or not selector.strip():
            return
        text = selector.strip()
        if len(text) > 120 or _parse_simple_selector(text) is None:
            return
        selector_hash = _stable_hash_prefix(text)
        if any(item.get("selector_hash_prefix") == selector_hash for item in candidates):
            return
        candidates.append(
            {
                "selector": text,
                "selector_hash_prefix": selector_hash,
                "candidate_strategy": strategy,
            }
        )

    add(current_selector, "current_schema_selector")
    normalized = _selector_field_name_slug(field_name)
    if normalized:
        add(f".{normalized}", "field_class_selector")
        add(f"#{normalized}", "field_id_selector")
        add(f"[data-testid={normalized}]", "field_data_testid_selector")
        add(f"[data-test={normalized}]", "field_data_test_selector")
        add(f"[itemprop={normalized}]", "field_itemprop_selector")
    if normalized in {"title", "headline", "name"}:
        add("h1", "semantic_title_heading_selector")
        add("title", "semantic_title_element_selector")
    elif normalized in {"description", "summary"}:
        add("meta[name=description]", "semantic_description_meta_selector")
        add("p", "semantic_description_paragraph_selector")
    elif normalized in {"body", "content", "article"}:
        add("article", "semantic_article_selector")
        add("main", "semantic_main_selector")
        add("body", "semantic_body_selector")
    return candidates[:limit]


def _selector_field_name_slug(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip().lower().replace("_", "-")
    text = re.sub(r"[^a-z0-9-]+", "-", text).strip("-")
    return text[:60]


def _selector_drift_candidate_selector_trial_evidence(
    db: Session,
    rows: list[GeneratedSiteCrawlerPayload],
    *,
    selector_candidates: list[dict[str, object]],
    source_byte_limit: int,
) -> dict[str, object]:
    candidate_states = [
        {
            "selector_hash_prefix": candidate.get("selector_hash_prefix"),
            "candidate_strategy": candidate.get("candidate_strategy"),
            "sampled_source_count": 0,
            "matched_source_count": 0,
            "non_empty_count": 0,
            "value_length_bucket_counts": {},
        }
        for candidate in selector_candidates
    ]
    source_candidate_count = 0
    source_artifact_read_count = 0
    source_artifact_missing_count = 0
    source_storage_path_missing_count = 0
    source_artifact_too_large_count = 0
    source_artifact_read_error_count = 0
    source_bytes_read = 0
    seen_sources: set[tuple[str, int]] = set()
    storage = None
    for row in rows:
        capture_kind = getattr(row, "source_capture_kind", None)
        capture_id = getattr(row, "source_capture_id", None)
        if not isinstance(capture_kind, str) or not isinstance(capture_id, int) or isinstance(capture_id, bool):
            continue
        source_key = (capture_kind, capture_id)
        if source_key in seen_sources:
            continue
        seen_sources.add(source_key)
        source_candidate_count += 1
        artifact = _source_capture_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
        if artifact is None:
            source_artifact_missing_count += 1
            continue
        storage_path = getattr(artifact, "storage_path", None)
        if not isinstance(storage_path, str) or not storage_path.strip():
            source_storage_path_missing_count += 1
            continue
        source_size = getattr(artifact, "size_bytes", None)
        if isinstance(source_size, int) and source_size > source_byte_limit:
            source_artifact_too_large_count += 1
            continue
        if storage is None:
            storage = build_artifact_storage()
        get_bytes = getattr(storage, "get_bytes", None)
        if not callable(get_bytes):
            source_artifact_read_error_count += 1
            continue
        try:
            source_bytes = get_bytes(storage_path)
        except Exception:
            source_artifact_read_error_count += 1
            continue
        if len(source_bytes) > source_byte_limit:
            source_artifact_too_large_count += 1
            continue
        source_artifact_read_count += 1
        source_bytes_read += len(source_bytes)
        html_index = _SimpleHtmlElementIndex.from_html(source_bytes.decode("utf-8", errors="replace"))
        for index, candidate in enumerate(selector_candidates):
            selector = candidate.get("selector")
            if not isinstance(selector, str):
                continue
            state = candidate_states[index]
            state["sampled_source_count"] = int(state["sampled_source_count"]) + 1
            value = _selector_trial_value(html_index, selector)
            if not value:
                continue
            state["matched_source_count"] = int(state["matched_source_count"]) + 1
            state["non_empty_count"] = int(state["non_empty_count"]) + 1
            buckets = state["value_length_bucket_counts"]
            if isinstance(buckets, dict):
                _increment_count(buckets, _count_bucket(len(value)))
    candidate_profiles: list[dict[str, object]] = []
    for state in candidate_states:
        sampled_source_count = _non_negative_int(state.get("sampled_source_count"))
        non_empty_count = _non_negative_int(state.get("non_empty_count"))
        profile = {
            "selector_hash_prefix": state.get("selector_hash_prefix"),
            "candidate_strategy": state.get("candidate_strategy"),
            "sampled_source_count": sampled_source_count,
            "matched_source_count": _non_negative_int(state.get("matched_source_count")),
            "non_empty_count": non_empty_count,
            "candidate_success_rate": _ratio_or_zero(non_empty_count, sampled_source_count),
            "value_length_bucket_counts": dict(sorted(state.get("value_length_bucket_counts", {}).items()))
            if isinstance(state.get("value_length_bucket_counts"), dict)
            else {},
            "raw_selector_returned": False,
            "raw_field_value_returned": False,
        }
        candidate_profiles.append(profile)
    candidate_profiles.sort(
        key=lambda item: (
            float(item.get("candidate_success_rate") or 0.0),
            int(item.get("non_empty_count") or 0),
        ),
        reverse=True,
    )
    return {
        "source_candidate_count": source_candidate_count,
        "source_artifact_read_count": source_artifact_read_count,
        "source_artifact_missing_count": source_artifact_missing_count,
        "source_storage_path_missing_count": source_storage_path_missing_count,
        "source_artifact_too_large_count": source_artifact_too_large_count,
        "source_artifact_read_error_count": source_artifact_read_error_count,
        "source_bytes_read": source_bytes_read,
        "candidate_profiles": candidate_profiles,
    }


def _selector_trial_value(html_index: "_SimpleHtmlElementIndex", selector: str) -> str:
    if selector.strip().lower().startswith("meta["):
        return html_index.first_attr(selector, "content")
    return html_index.first_text(selector)


def _selector_repair_trial_row_from_profile(
    profile: dict[str, object],
) -> GeneratedSiteCrawlerSelectorRepairTrial | None:
    request_id = _optional_positive_int(profile.get("request_id"), field_name="request_id")
    if request_id is None:
        return None
    best_candidate = profile.get("best_candidate_profile")
    best_candidate_profile = best_candidate if isinstance(best_candidate, dict) else {}
    selector_hash_prefix = _plain_hash_prefix(str(best_candidate_profile.get("selector_hash_prefix")))
    field_hash_prefix = _plain_hash_prefix(str(profile.get("field_name_hash_prefix")))
    trial_status = _low_cardinality_value(profile.get("trial_status"), fallback="unknown")
    source_profile = _low_cardinality_value(profile.get("profile"), fallback="unknown")
    max_source_bytes = _required_positive_int(profile.get("max_source_bytes"), field_name="max_source_bytes")
    max_candidate_selectors = _bounded_selector_candidate_limit(profile.get("max_candidate_selectors"))
    min_candidate_success_rate = _ratio(
        profile.get("min_candidate_success_rate"),
        field_name="min_candidate_success_rate",
    )
    trial_key = _selector_repair_trial_key(
        request_id=request_id,
        source_profile=source_profile,
        field_name_hash_prefix=field_hash_prefix,
        selector_hash_prefix=selector_hash_prefix,
        max_source_bytes=max_source_bytes,
        max_candidate_selectors=max_candidate_selectors,
        min_candidate_success_rate=min_candidate_success_rate,
    )
    trial_evidence = profile.get("trial_evidence") if isinstance(profile.get("trial_evidence"), dict) else {}
    return GeneratedSiteCrawlerSelectorRepairTrial(
        trial_key=trial_key,
        request_id=request_id,
        site_crawler_id=_optional_positive_int(profile.get("site_crawler_id"), field_name="site_crawler_id"),
        generated_run_id=_optional_positive_int(profile.get("generated_run_id"), field_name="generated_run_id"),
        script_id=_optional_positive_int(profile.get("script_id"), field_name="script_id"),
        source_profile=source_profile,
        trial_status=trial_status,
        field_name_hash_prefix=field_hash_prefix,
        selector_hash_prefix=selector_hash_prefix,
        candidate_strategy=_low_cardinality_value(best_candidate_profile.get("candidate_strategy"), fallback="unknown"),
        candidate_success_rate=_optional_row_ratio(best_candidate_profile.get("candidate_success_rate")),
        sampled_source_count=_non_negative_int(best_candidate_profile.get("sampled_source_count")),
        source_artifact_read_count=_non_negative_int(trial_evidence.get("source_artifact_read_count")),
        source_bytes_read=_non_negative_int(trial_evidence.get("source_bytes_read")),
        max_source_bytes=max_source_bytes,
        max_candidate_selectors=max_candidate_selectors,
        min_candidate_success_rate=min_candidate_success_rate,
        evidence_json=_selector_repair_trial_evidence_from_profile(profile),
    )


def _selector_repair_trial_key(
    *,
    request_id: int,
    source_profile: str,
    field_name_hash_prefix: str | None,
    selector_hash_prefix: str | None,
    max_source_bytes: int,
    max_candidate_selectors: int,
    min_candidate_success_rate: float,
) -> str:
    key_payload = {
        "request_id": request_id,
        "source_profile": source_profile,
        "field_name_hash_prefix": field_name_hash_prefix,
        "selector_hash_prefix": selector_hash_prefix,
        "max_source_bytes": max_source_bytes,
        "max_candidate_selectors": max_candidate_selectors,
        "min_candidate_success_rate": min_candidate_success_rate,
    }
    encoded = json.dumps(key_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _selector_repair_trial_evidence_from_profile(profile: dict[str, object]) -> dict[str, object]:
    best_candidate = profile.get("best_candidate_profile")
    best_candidate_profile = best_candidate if isinstance(best_candidate, dict) else {}
    trial_evidence = profile.get("trial_evidence") if isinstance(profile.get("trial_evidence"), dict) else {}
    return {
        "profile": "generated-site-crawler-selector-repair-trial-ledger-evidence-v1",
        "source_profile": profile.get("profile"),
        "request_found": bool(profile.get("request_found")),
        "site_crawler_found": profile.get("site_crawler_found"),
        "field_in_current_schema": bool(profile.get("field_in_current_schema")),
        "payload_truncated": bool(profile.get("payload_truncated")),
        "sampled_payload_count": _non_negative_int(profile.get("sampled_payload_count")),
        "candidate_selector_count": _non_negative_int(profile.get("candidate_selector_count")),
        "trial_status": _low_cardinality_value(profile.get("trial_status"), fallback="unknown"),
        "recommended_action": _low_cardinality_value(profile.get("recommended_action"), fallback="unknown"),
        "expected_schema_version_hash_prefix": _plain_hash_prefix(str(profile.get("expected_schema_version"))),
        "expected_selector_version_hash_prefix": _plain_hash_prefix(str(profile.get("expected_selector_version"))),
        "field_name_hash_prefix": _plain_hash_prefix(str(profile.get("field_name_hash_prefix"))),
        "best_candidate_profile": {
            "selector_hash_prefix": _plain_hash_prefix(str(best_candidate_profile.get("selector_hash_prefix"))),
            "candidate_strategy": _low_cardinality_value(
                best_candidate_profile.get("candidate_strategy"),
                fallback="unknown",
            ),
            "sampled_source_count": _non_negative_int(best_candidate_profile.get("sampled_source_count")),
            "matched_source_count": _non_negative_int(best_candidate_profile.get("matched_source_count")),
            "non_empty_count": _non_negative_int(best_candidate_profile.get("non_empty_count")),
            "candidate_success_rate": _optional_row_ratio(best_candidate_profile.get("candidate_success_rate")),
            "value_length_bucket_counts": dict(best_candidate_profile.get("value_length_bucket_counts") or {})
            if isinstance(best_candidate_profile.get("value_length_bucket_counts"), dict)
            else {},
        },
        "trial_evidence": {
            "source_candidate_count": _non_negative_int(trial_evidence.get("source_candidate_count")),
            "source_artifact_read_count": _non_negative_int(trial_evidence.get("source_artifact_read_count")),
            "source_artifact_missing_count": _non_negative_int(trial_evidence.get("source_artifact_missing_count")),
            "source_storage_path_missing_count": _non_negative_int(
                trial_evidence.get("source_storage_path_missing_count"),
            ),
            "source_artifact_too_large_count": _non_negative_int(
                trial_evidence.get("source_artifact_too_large_count"),
            ),
            "source_artifact_read_error_count": _non_negative_int(
                trial_evidence.get("source_artifact_read_error_count"),
            ),
            "source_bytes_read": _non_negative_int(trial_evidence.get("source_bytes_read")),
        },
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "request_json_returned": False,
    }


def _serialize_selector_repair_trial_ledger_row(
    row: GeneratedSiteCrawlerSelectorRepairTrial,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "request_id": getattr(row, "request_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "trial_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "trial_key", ""))),
        "source_profile": getattr(row, "source_profile", None),
        "trial_status": getattr(row, "trial_status", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "candidate_strategy": getattr(row, "candidate_strategy", None),
        "candidate_success_rate": _optional_row_ratio(getattr(row, "candidate_success_rate", None)),
        "sampled_source_count": getattr(row, "sampled_source_count", None),
        "source_artifact_read_count": getattr(row, "source_artifact_read_count", None),
        "source_bytes_read": getattr(row, "source_bytes_read", None),
        "max_source_bytes": getattr(row, "max_source_bytes", None),
        "max_candidate_selectors": getattr(row, "max_candidate_selectors", None),
        "min_candidate_success_rate": getattr(row, "min_candidate_success_rate", None),
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "request_json_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _selector_repair_approval_row_from_trial(
    trial: GeneratedSiteCrawlerSelectorRepairTrial,
    *,
    decision: str,
    reviewer_id: str,
    review_note: str | None,
) -> GeneratedSiteCrawlerSelectorRepairApproval:
    reviewer_hash_prefix = _stable_hash_prefix(reviewer_id)
    approval_status = _selector_repair_approval_status(trial, decision=decision)
    min_success_rate = _optional_row_ratio(getattr(trial, "min_candidate_success_rate", None))
    if min_success_rate is None:
        min_success_rate = 1.0
    approval_key = _selector_repair_approval_key(
        trial_key=str(getattr(trial, "trial_key", "")),
        decision=decision,
        reviewer_id_hash_prefix=reviewer_hash_prefix,
    )
    return GeneratedSiteCrawlerSelectorRepairApproval(
        approval_key=approval_key,
        trial_id=_required_positive_int(getattr(trial, "id", None), field_name="trial_id"),
        request_id=_required_positive_int(getattr(trial, "request_id", None), field_name="request_id"),
        site_crawler_id=_optional_positive_int(getattr(trial, "site_crawler_id", None), field_name="site_crawler_id"),
        generated_run_id=_optional_positive_int(getattr(trial, "generated_run_id", None), field_name="generated_run_id"),
        script_id=_optional_positive_int(getattr(trial, "script_id", None), field_name="script_id"),
        reviewer_id_hash_prefix=reviewer_hash_prefix,
        decision=decision,
        approval_status=approval_status,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(trial, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(trial, "selector_hash_prefix", ""))),
        candidate_success_rate=_optional_row_ratio(getattr(trial, "candidate_success_rate", None)),
        min_candidate_success_rate=min_success_rate,
        evidence_json=_selector_repair_approval_evidence_from_trial(
            trial,
            decision=decision,
            review_note=review_note,
            approval_status=approval_status,
        ),
    )


def _selector_repair_approval_status(
    trial: GeneratedSiteCrawlerSelectorRepairTrial,
    *,
    decision: str,
) -> str:
    if decision == "reject":
        return "rejected_by_reviewer"
    if decision == "needs_llm_repair":
        return "requires_generated_spec_or_llm_repair"
    candidate_success_rate = _optional_row_ratio(getattr(trial, "candidate_success_rate", None))
    min_success_rate = _optional_row_ratio(getattr(trial, "min_candidate_success_rate", None))
    selector_hash_prefix = _plain_hash_prefix(str(getattr(trial, "selector_hash_prefix", "")))
    if getattr(trial, "trial_status", None) != "candidate_selector_trial_passed":
        return "blocked_trial_not_passed"
    if selector_hash_prefix is None:
        return "blocked_missing_selector_hash"
    if candidate_success_rate is None or min_success_rate is None or candidate_success_rate < min_success_rate:
        return "blocked_success_rate_below_threshold"
    if _non_negative_int(getattr(trial, "source_artifact_read_count", None)) <= 0:
        return "blocked_missing_source_artifact_evidence"
    return "approved_for_selector_update_proposal"


def _selector_repair_approval_key(
    *,
    trial_key: str,
    decision: str,
    reviewer_id_hash_prefix: str,
) -> str:
    payload = {
        "trial_key": _stable_hash_prefix(trial_key, length=32),
        "decision": decision,
        "reviewer_id_hash_prefix": reviewer_id_hash_prefix,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _selector_repair_approval_evidence_from_trial(
    trial: GeneratedSiteCrawlerSelectorRepairTrial,
    *,
    decision: str,
    review_note: str | None,
    approval_status: str,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-repair-approval-evidence-v1",
        "source_trial_profile": getattr(trial, "source_profile", None),
        "trial_key_hash_prefix": _stable_hash_prefix(str(getattr(trial, "trial_key", ""))),
        "decision": decision,
        "approval_status": approval_status,
        "review_note_hash_prefix": _stable_hash_prefix(review_note) if review_note else None,
        "trial_status": getattr(trial, "trial_status", None),
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(trial, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(trial, "selector_hash_prefix", ""))),
        "candidate_strategy": getattr(trial, "candidate_strategy", None),
        "candidate_success_rate": _optional_row_ratio(getattr(trial, "candidate_success_rate", None)),
        "min_candidate_success_rate": _optional_row_ratio(getattr(trial, "min_candidate_success_rate", None)),
        "sampled_source_count": _non_negative_int(getattr(trial, "sampled_source_count", None)),
        "source_artifact_read_count": _non_negative_int(getattr(trial, "source_artifact_read_count", None)),
        "source_bytes_read": _non_negative_int(getattr(trial, "source_bytes_read", None)),
        "selector_update_written": False,
        "selector_update_proposal_written": approval_status == "approved_for_selector_update_proposal",
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "review_note_returned": False,
    }


def _serialize_selector_repair_approval_row(
    row: GeneratedSiteCrawlerSelectorRepairApproval,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "trial_id": getattr(row, "trial_id", None),
        "request_id": getattr(row, "request_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "approval_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "approval_key", ""))),
        "reviewer_id_hash_prefix": getattr(row, "reviewer_id_hash_prefix", None),
        "decision": getattr(row, "decision", None),
        "approval_status": getattr(row, "approval_status", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "candidate_success_rate": _optional_row_ratio(getattr(row, "candidate_success_rate", None)),
        "min_candidate_success_rate": _optional_row_ratio(getattr(row, "min_candidate_success_rate", None)),
        "selector_update_proposal_allowed": (
            getattr(row, "approval_status", None) == "approved_for_selector_update_proposal"
        ),
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _selector_update_proposal_row_from_approval(
    approval: GeneratedSiteCrawlerSelectorRepairApproval,
) -> GeneratedSiteCrawlerSelectorUpdateProposal:
    proposal_status = _selector_update_proposal_status(approval)
    proposal_key = _selector_update_proposal_key(
        approval_key=str(getattr(approval, "approval_key", "")),
        proposal_status=proposal_status,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(approval, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(approval, "selector_hash_prefix", ""))),
    )
    min_success_rate = _optional_row_ratio(getattr(approval, "min_candidate_success_rate", None))
    if min_success_rate is None:
        min_success_rate = 1.0
    return GeneratedSiteCrawlerSelectorUpdateProposal(
        proposal_key=proposal_key,
        approval_id=_required_positive_int(getattr(approval, "id", None), field_name="approval_id"),
        trial_id=_required_positive_int(getattr(approval, "trial_id", None), field_name="trial_id"),
        request_id=_required_positive_int(getattr(approval, "request_id", None), field_name="request_id"),
        site_crawler_id=_optional_positive_int(getattr(approval, "site_crawler_id", None), field_name="site_crawler_id"),
        generated_run_id=_optional_positive_int(
            getattr(approval, "generated_run_id", None),
            field_name="generated_run_id",
        ),
        script_id=_optional_positive_int(getattr(approval, "script_id", None), field_name="script_id"),
        proposal_status=proposal_status,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(approval, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(approval, "selector_hash_prefix", ""))),
        candidate_strategy=_selector_approval_candidate_strategy(approval),
        candidate_success_rate=_optional_row_ratio(getattr(approval, "candidate_success_rate", None)),
        min_candidate_success_rate=min_success_rate,
        proposal_json=_selector_update_proposal_json_from_approval(approval, proposal_status=proposal_status),
    )


def _selector_update_proposal_status(approval: GeneratedSiteCrawlerSelectorRepairApproval) -> str:
    if getattr(approval, "approval_status", None) != "approved_for_selector_update_proposal":
        return "blocked_approval_not_approved"
    if _plain_hash_prefix(str(getattr(approval, "selector_hash_prefix", ""))) is None:
        return "blocked_missing_selector_hash"
    if _plain_hash_prefix(str(getattr(approval, "field_name_hash_prefix", ""))) is None:
        return "blocked_missing_field_hash"
    return "pending_selector_materialization"


def _selector_update_proposal_key(
    *,
    approval_key: str,
    proposal_status: str,
    field_name_hash_prefix: str | None,
    selector_hash_prefix: str | None,
) -> str:
    payload = {
        "approval_key": _stable_hash_prefix(approval_key, length=32),
        "proposal_status": proposal_status,
        "field_name_hash_prefix": field_name_hash_prefix,
        "selector_hash_prefix": selector_hash_prefix,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _selector_approval_candidate_strategy(approval: GeneratedSiteCrawlerSelectorRepairApproval) -> str | None:
    evidence = getattr(approval, "evidence_json", None)
    if isinstance(evidence, dict):
        return _low_cardinality_value(evidence.get("candidate_strategy"), fallback="unknown")
    return None


def _selector_update_proposal_json_from_approval(
    approval: GeneratedSiteCrawlerSelectorRepairApproval,
    *,
    proposal_status: str,
) -> dict[str, object]:
    approval_evidence = getattr(approval, "evidence_json", None)
    evidence = approval_evidence if isinstance(approval_evidence, dict) else {}
    return {
        "profile": "generated-site-crawler-selector-update-proposal-v1",
        "approval_key_hash_prefix": _stable_hash_prefix(str(getattr(approval, "approval_key", ""))),
        "approval_status": getattr(approval, "approval_status", None),
        "proposal_status": proposal_status,
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(approval, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(approval, "selector_hash_prefix", ""))),
        "candidate_strategy": _low_cardinality_value(evidence.get("candidate_strategy"), fallback="unknown"),
        "candidate_success_rate": _optional_row_ratio(getattr(approval, "candidate_success_rate", None)),
        "min_candidate_success_rate": _optional_row_ratio(getattr(approval, "min_candidate_success_rate", None)),
        "selector_materialization_required": True,
        "selector_update_written": False,
        "crawler_updated": False,
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "request_json_returned": False,
        "next_required_step": (
            "materialize_candidate_selector_under_review_before_crawler_schema_update"
            if proposal_status == "pending_selector_materialization"
            else "resolve_blocked_selector_repair_approval"
        ),
    }


def _serialize_selector_update_proposal_row(
    row: GeneratedSiteCrawlerSelectorUpdateProposal,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "approval_id": getattr(row, "approval_id", None),
        "trial_id": getattr(row, "trial_id", None),
        "request_id": getattr(row, "request_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "proposal_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "proposal_key", ""))),
        "proposal_status": getattr(row, "proposal_status", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "candidate_strategy": getattr(row, "candidate_strategy", None),
        "candidate_success_rate": _optional_row_ratio(getattr(row, "candidate_success_rate", None)),
        "min_candidate_success_rate": _optional_row_ratio(getattr(row, "min_candidate_success_rate", None)),
        "selector_materialization_required": True,
        "selector_update_written": False,
        "crawler_updated": False,
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _selector_materialization_request_row_from_proposal(
    proposal: GeneratedSiteCrawlerSelectorUpdateProposal,
    *,
    materialization_kind: str,
) -> GeneratedSiteCrawlerSelectorMaterializationRequest:
    materialization_status = _selector_materialization_request_status(proposal)
    request_key = _selector_materialization_request_key(
        proposal_key=str(getattr(proposal, "proposal_key", "")),
        materialization_kind=materialization_kind,
        materialization_status=materialization_status,
    )
    return GeneratedSiteCrawlerSelectorMaterializationRequest(
        request_key=request_key,
        proposal_id=_required_positive_int(getattr(proposal, "id", None), field_name="proposal_id"),
        approval_id=_required_positive_int(getattr(proposal, "approval_id", None), field_name="approval_id"),
        trial_id=_required_positive_int(getattr(proposal, "trial_id", None), field_name="trial_id"),
        request_id=_required_positive_int(getattr(proposal, "request_id", None), field_name="request_id"),
        site_crawler_id=_optional_positive_int(getattr(proposal, "site_crawler_id", None), field_name="site_crawler_id"),
        generated_run_id=_optional_positive_int(
            getattr(proposal, "generated_run_id", None),
            field_name="generated_run_id",
        ),
        script_id=_optional_positive_int(getattr(proposal, "script_id", None), field_name="script_id"),
        materialization_kind=materialization_kind,
        materialization_status=materialization_status,
        attempt_count=0,
        max_attempts=3,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(proposal, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(proposal, "selector_hash_prefix", ""))),
        request_json=_selector_materialization_request_json_from_proposal(
            proposal,
            materialization_kind=materialization_kind,
            materialization_status=materialization_status,
        ),
    )


def _selector_materialization_request_status(proposal: GeneratedSiteCrawlerSelectorUpdateProposal) -> str:
    if getattr(proposal, "proposal_status", None) != "pending_selector_materialization":
        return "blocked_proposal_not_pending_materialization"
    if _plain_hash_prefix(str(getattr(proposal, "selector_hash_prefix", ""))) is None:
        return "blocked_missing_selector_hash"
    if _plain_hash_prefix(str(getattr(proposal, "field_name_hash_prefix", ""))) is None:
        return "blocked_missing_field_hash"
    return "pending"


def _selector_materialization_request_key(
    *,
    proposal_key: str,
    materialization_kind: str,
    materialization_status: str,
) -> str:
    payload = {
        "proposal_key": _stable_hash_prefix(proposal_key, length=32),
        "materialization_kind": materialization_kind,
        "materialization_status": materialization_status,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _selector_materialization_request_json_from_proposal(
    proposal: GeneratedSiteCrawlerSelectorUpdateProposal,
    *,
    materialization_kind: str,
    materialization_status: str,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-materialization-request-v1",
        "proposal_key_hash_prefix": _stable_hash_prefix(str(getattr(proposal, "proposal_key", ""))),
        "proposal_status": getattr(proposal, "proposal_status", None),
        "materialization_kind": materialization_kind,
        "materialization_status": materialization_status,
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(proposal, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(proposal, "selector_hash_prefix", ""))),
        "candidate_strategy": getattr(proposal, "candidate_strategy", None),
        "candidate_success_rate": _optional_row_ratio(getattr(proposal, "candidate_success_rate", None)),
        "min_candidate_success_rate": _optional_row_ratio(getattr(proposal, "min_candidate_success_rate", None)),
        "selector_materialized": False,
        "selector_update_written": False,
        "crawler_updated": False,
        "llm_called": False,
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "next_required_step": (
            "run_selector_materialization_worker"
            if materialization_status == "pending"
            else "resolve_blocked_selector_update_proposal"
        ),
    }


def _serialize_selector_materialization_request_row(
    row: GeneratedSiteCrawlerSelectorMaterializationRequest,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "proposal_id": getattr(row, "proposal_id", None),
        "approval_id": getattr(row, "approval_id", None),
        "trial_id": getattr(row, "trial_id", None),
        "request_id": getattr(row, "request_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "request_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "request_key", ""))),
        "materialization_kind": getattr(row, "materialization_kind", None),
        "materialization_status": getattr(row, "materialization_status", None),
        "attempt_count": getattr(row, "attempt_count", None),
        "max_attempts": getattr(row, "max_attempts", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "selector_materialized": False,
        "selector_update_written": False,
        "crawler_updated": False,
        "raw_selector_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _selector_materialization_plan_from_request(
    row: GeneratedSiteCrawlerSelectorMaterializationRequest,
) -> dict[str, object]:
    materialization_kind = _low_cardinality_value(
        getattr(row, "materialization_kind", None),
        fallback="unknown",
    )
    request_json = getattr(row, "request_json", None)
    request_payload = request_json if isinstance(request_json, dict) else {}
    candidate_strategy = _low_cardinality_value(
        request_payload.get("candidate_strategy"),
        fallback="unknown",
    )
    field_hash = _plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", "")))
    selector_hash = _plain_hash_prefix(str(getattr(row, "selector_hash_prefix", "")))
    patch_plan_key_payload = {
        "request_key": _stable_hash_prefix(str(getattr(row, "request_key", "")), length=32),
        "materialization_kind": materialization_kind,
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "candidate_strategy": candidate_strategy,
    }
    encoded = json.dumps(patch_plan_key_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    patch_plan_key_hash_prefix = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]
    return {
        "profile": "generated-site-crawler-selector-materialization-plan-v1",
        "materialization_kind": materialization_kind,
        "selector_patch_artifact_status": "planned_selector_patch_artifact_pending_materialization",
        "selector_patch_artifact_hash_prefix": patch_plan_key_hash_prefix,
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "candidate_strategy": candidate_strategy,
        "candidate_success_rate": _optional_row_ratio(request_payload.get("candidate_success_rate")),
        "min_candidate_success_rate": _optional_row_ratio(request_payload.get("min_candidate_success_rate")),
        "generated_spec_repair_required": materialization_kind == "generated_spec_selector_materialization",
        "manual_selector_patch_required": materialization_kind == "manual_selector_materialization",
        "selector_materialized": False,
        "selector_update_written": False,
        "crawler_updated": False,
        "llm_called": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_stored": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "request_json_returned": False,
        "next_required_step": (
            "materialize_reviewed_selector_patch_artifact"
            if materialization_kind == "generated_spec_selector_materialization"
            else "attach_reviewed_manual_selector_patch_artifact"
        ),
    }


def _materialize_deterministic_selector_patch_artifact(
    db: Session,
    request: GeneratedSiteCrawlerSelectorMaterializationRequest,
    repair_request: GeneratedCrawlerAutomationRequest | None,
    crawler: GeneratedSiteCrawler | None,
    payload_rows: list[GeneratedSiteCrawlerPayload],
    *,
    max_source_bytes: int,
    max_candidate_selectors: int,
) -> dict[str, object]:
    findings: list[str] = []
    if getattr(request, "materialization_status", None) != "materialization_plan_recorded":
        findings.append("materialization_plan_not_recorded")
    if getattr(request, "materialization_kind", None) != "generated_spec_selector_materialization":
        findings.append("materialization_kind_not_deterministic")
    if repair_request is None:
        findings.append("repair_request_not_found")
    if crawler is None:
        findings.append("site_crawler_not_found")
    field_hash = _plain_hash_prefix(str(getattr(request, "field_name_hash_prefix", "")))
    selector_hash = _plain_hash_prefix(str(getattr(request, "selector_hash_prefix", "")))
    if field_hash is None:
        findings.append("missing_field_hash")
    if selector_hash is None:
        findings.append("missing_selector_hash")
    target_field: dict[str, str] | None = None
    if crawler is not None:
        target_field = _selector_drift_expected_field_by_hash(
            _frontier_payload_schema_fields(getattr(crawler, "field_schema_json", None)),
            field_name_hash_prefix=field_hash,
        )
        if target_field is None:
            findings.append("field_not_found_in_current_schema")
    request_json = getattr(repair_request, "request_json", None) if repair_request is not None else None
    request_payload = request_json if isinstance(request_json, dict) else {}
    repair_candidate = (
        request_payload.get("repair_candidate")
        if isinstance(request_payload.get("repair_candidate"), dict)
        else {}
    )
    field_name = target_field.get("name") if isinstance(target_field, dict) else repair_candidate.get("field_name")
    selector_candidates = _selector_drift_candidate_selectors(
        field_name=str(field_name or ""),
        current_selector=target_field.get("selector") if isinstance(target_field, dict) else None,
        limit=max_candidate_selectors,
    )
    matched_candidate = next(
        (
            candidate
            for candidate in selector_candidates
            if candidate.get("selector_hash_prefix") == selector_hash
        ),
        None,
    )
    if matched_candidate is None:
        findings.append("matching_deterministic_selector_candidate_not_found")
    trial_evidence = _selector_drift_candidate_selector_trial_evidence(
        db,
        payload_rows,
        selector_candidates=selector_candidates,
        source_byte_limit=max_source_bytes,
    )
    candidate_profiles = trial_evidence.get("candidate_profiles")
    candidate_profile = next(
        (
            candidate
            for candidate in candidate_profiles
            if isinstance(candidate, dict) and candidate.get("selector_hash_prefix") == selector_hash
        ),
        None,
    ) if isinstance(candidate_profiles, list) else None
    materialization_request_json = getattr(request, "request_json", None)
    min_success_rate = (
        _optional_row_ratio(materialization_request_json.get("min_candidate_success_rate"))
        if isinstance(materialization_request_json, dict)
        else None
    )
    if min_success_rate is None:
        min_success_rate = 0.8
    candidate_success_rate = (
        _optional_row_ratio(candidate_profile.get("candidate_success_rate"))
        if isinstance(candidate_profile, dict)
        else None
    )
    if _non_negative_int(trial_evidence.get("source_artifact_read_count")) <= 0:
        findings.append("source_artifact_evidence_missing")
    if candidate_success_rate is None or candidate_success_rate < min_success_rate:
        findings.append("candidate_success_rate_below_threshold")
    selector = matched_candidate.get("selector") if isinstance(matched_candidate, dict) else None
    if not isinstance(selector, str) or not selector.strip():
        findings.append("selector_text_missing")
    materialization_status = (
        "selector_patch_artifact_materialized"
        if not findings
        else "blocked_deterministic_selector_patch_materialization"
    )
    patch_payload: dict[str, object] | None = None
    if materialization_status == "selector_patch_artifact_materialized" and isinstance(selector, str):
        patch_payload = {
            "profile": "generated-site-crawler-selector-patch-v1",
            "field_name_hash_prefix": field_hash,
            "selector_hash_prefix": selector_hash,
            "selector_version": f"selector-patch-{getattr(request, 'id', 'unknown')}",
            "operations": [
                {
                    "op": "replace_selector",
                    "field_name_hash_prefix": field_hash,
                    "selector_hash_prefix": selector_hash,
                    "selector": selector.strip(),
                }
            ],
        }
    return {
        "profile": "generated-site-crawler-deterministic-selector-patch-materialization-v1",
        "materialization_status": materialization_status,
        "field_name_hash_prefix": field_hash,
        "selector_hash_prefix": selector_hash,
        "candidate_strategy": _low_cardinality_value(
            matched_candidate.get("candidate_strategy") if isinstance(matched_candidate, dict) else None,
            fallback="unknown",
        ),
        "candidate_success_rate": candidate_success_rate,
        "min_candidate_success_rate": min_success_rate,
        "source_artifact_read_count": _non_negative_int(trial_evidence.get("source_artifact_read_count")),
        "source_bytes_read": _non_negative_int(trial_evidence.get("source_bytes_read")),
        "candidate_selector_count": len(selector_candidates),
        "patch_operation_count": 1 if patch_payload is not None else 0,
        "findings": findings,
        "selector_patch_artifact_written": patch_payload is not None,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "raw_url_returned": False,
        "private_patch_payload": patch_payload,
    }


def _deterministic_selector_patch_storage_key(
    request: GeneratedSiteCrawlerSelectorMaterializationRequest,
    *,
    patch_digest: str,
) -> str:
    crawler_id = getattr(request, "site_crawler_id", None)
    request_id = getattr(request, "id", None)
    digest_prefix = _digest_hash_prefix(patch_digest, length=24) or _stable_hash_prefix(patch_digest, length=24)
    return f"selector-patches/crawler-{crawler_id}/materialization-{request_id}/{digest_prefix}.json"


def _selector_patch_artifact_row_from_request(
    request: GeneratedSiteCrawlerSelectorMaterializationRequest,
    *,
    patch_storage_key: str,
    patch_digest: str,
    patch_size_bytes: int,
    patch_content_type: str,
    patch_schema_version: str,
) -> GeneratedSiteCrawlerSelectorPatchArtifact:
    patch_status = _selector_patch_artifact_status(request)
    patch_artifact_key = _selector_patch_artifact_key(
        request_key=str(getattr(request, "request_key", "")),
        patch_digest=patch_digest,
        patch_storage_key=patch_storage_key,
        patch_schema_version=patch_schema_version,
    )
    return GeneratedSiteCrawlerSelectorPatchArtifact(
        patch_artifact_key=patch_artifact_key,
        materialization_request_id=_required_positive_int(getattr(request, "id", None), field_name="materialization_request_id"),
        proposal_id=_required_positive_int(getattr(request, "proposal_id", None), field_name="proposal_id"),
        approval_id=_required_positive_int(getattr(request, "approval_id", None), field_name="approval_id"),
        trial_id=_required_positive_int(getattr(request, "trial_id", None), field_name="trial_id"),
        request_id=_required_positive_int(getattr(request, "request_id", None), field_name="request_id"),
        site_crawler_id=_optional_positive_int(getattr(request, "site_crawler_id", None), field_name="site_crawler_id"),
        generated_run_id=_optional_positive_int(
            getattr(request, "generated_run_id", None),
            field_name="generated_run_id",
        ),
        script_id=_optional_positive_int(getattr(request, "script_id", None), field_name="script_id"),
        patch_status=patch_status,
        materialization_kind=_low_cardinality_value(getattr(request, "materialization_kind", None), fallback="unknown"),
        patch_storage_key=patch_storage_key,
        patch_digest=patch_digest,
        patch_size_bytes=patch_size_bytes,
        patch_content_type=patch_content_type,
        patch_schema_version=patch_schema_version,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(request, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(request, "selector_hash_prefix", ""))),
        patch_json=_selector_patch_artifact_json_from_request(
            request,
            patch_status=patch_status,
            patch_storage_key=patch_storage_key,
            patch_digest=patch_digest,
            patch_size_bytes=patch_size_bytes,
            patch_content_type=patch_content_type,
            patch_schema_version=patch_schema_version,
        ),
    )


def _selector_patch_artifact_status(request: GeneratedSiteCrawlerSelectorMaterializationRequest) -> str:
    if getattr(request, "materialization_status", None) != "materialization_plan_recorded":
        return "blocked_materialization_plan_not_recorded"
    if _plain_hash_prefix(str(getattr(request, "selector_hash_prefix", ""))) is None:
        return "blocked_missing_selector_hash"
    if _plain_hash_prefix(str(getattr(request, "field_name_hash_prefix", ""))) is None:
        return "blocked_missing_field_hash"
    return "selector_patch_artifact_recorded"


def _selector_patch_artifact_key(
    *,
    request_key: str,
    patch_digest: str,
    patch_storage_key: str,
    patch_schema_version: str,
) -> str:
    payload = {
        "request_key": _stable_hash_prefix(request_key, length=32),
        "patch_digest": patch_digest,
        "patch_storage_key_hash_prefix": _stable_hash_prefix(patch_storage_key, length=32),
        "patch_schema_version": patch_schema_version,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _selector_patch_artifact_json_from_request(
    request: GeneratedSiteCrawlerSelectorMaterializationRequest,
    *,
    patch_status: str,
    patch_storage_key: str,
    patch_digest: str,
    patch_size_bytes: int,
    patch_content_type: str,
    patch_schema_version: str,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-artifact-v1",
        "materialization_request_key_hash_prefix": _stable_hash_prefix(str(getattr(request, "request_key", ""))),
        "materialization_request_status": getattr(request, "materialization_status", None),
        "patch_status": patch_status,
        "materialization_kind": _low_cardinality_value(getattr(request, "materialization_kind", None), fallback="unknown"),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(patch_storage_key),
        "patch_digest_prefix": _digest_hash_prefix(patch_digest),
        "patch_size_bytes": patch_size_bytes,
        "patch_content_type": patch_content_type,
        "patch_schema_version": patch_schema_version,
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(request, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(request, "selector_hash_prefix", ""))),
        "selector_materialized": patch_status == "selector_patch_artifact_recorded",
        "selector_update_written": False,
        "crawler_updated": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "request_json_returned": False,
        "next_required_step": (
            "review_and_apply_selector_patch_to_crawler_schema"
            if patch_status == "selector_patch_artifact_recorded"
            else "resolve_blocked_selector_materialization_request"
        ),
    }


def _selector_patch_artifact_public_json(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-artifact-public-summary-v1",
        "patch_artifact_id": getattr(row, "id", None),
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_status": getattr(row, "patch_status", None),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "patch_size_bytes": getattr(row, "patch_size_bytes", None),
        "patch_content_type": getattr(row, "patch_content_type", None),
        "patch_schema_version": getattr(row, "patch_schema_version", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
    }


def _serialize_selector_patch_artifact_row(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "materialization_request_id": getattr(row, "materialization_request_id", None),
        "proposal_id": getattr(row, "proposal_id", None),
        "approval_id": getattr(row, "approval_id", None),
        "trial_id": getattr(row, "trial_id", None),
        "request_id": getattr(row, "request_id", None),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "script_id": getattr(row, "script_id", None),
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_status": getattr(row, "patch_status", None),
        "materialization_kind": getattr(row, "materialization_kind", None),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "patch_size_bytes": getattr(row, "patch_size_bytes", None),
        "patch_content_type": getattr(row, "patch_content_type", None),
        "patch_schema_version": getattr(row, "patch_schema_version", None),
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
        "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
        "post_apply_live_trial_status": getattr(row, "post_apply_live_trial_status", None),
        "promotion_status": getattr(row, "promotion_status", None),
        "rollback_status": getattr(row, "rollback_status", None),
        "selector_materialized": getattr(row, "patch_status", None)
        in {
            "selector_patch_artifact_recorded",
            "selector_patch_artifact_verified",
            "selector_patch_applied_to_crawler_schema",
            "selector_patch_promoted",
        },
        "selector_update_written": getattr(row, "application_status", None)
        == "applied_selector_patch_to_crawler_schema",
        "crawler_updated": getattr(row, "application_status", None) == "applied_selector_patch_to_crawler_schema",
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _verify_selector_patch_artifact_bytes(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    max_patch_bytes: int,
) -> dict[str, object]:
    patch_size = _optional_non_negative_row_int(getattr(row, "patch_size_bytes", None)) or 0
    patch_storage_key = getattr(row, "patch_storage_key", None)
    patch_digest = str(getattr(row, "patch_digest", "") or "").strip().lower()
    if patch_size > max_patch_bytes:
        return _selector_patch_artifact_verification_summary(
            row,
            verification_status="blocked_patch_size_over_limit",
            patch_read_bytes=0,
            max_patch_bytes=max_patch_bytes,
            digest_verified=False,
            size_verified=False,
            schema_verified=False,
            field_selector_hash_verified=False,
            findings=["patch_size_over_limit"],
        )
    storage = build_artifact_storage()
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise ValueError("artifact storage backend must implement get_bytes")
    patch_bytes = get_bytes(str(patch_storage_key))
    patch_read_bytes = len(patch_bytes)
    if patch_read_bytes > max_patch_bytes:
        return _selector_patch_artifact_verification_summary(
            row,
            verification_status="blocked_patch_read_over_limit",
            patch_read_bytes=patch_read_bytes,
            max_patch_bytes=max_patch_bytes,
            digest_verified=False,
            size_verified=False,
            schema_verified=False,
            field_selector_hash_verified=False,
            findings=["patch_read_over_limit"],
        )
    computed_digest = "sha256:" + hashlib.sha256(patch_bytes).hexdigest()
    digest_verified = patch_digest in {computed_digest, computed_digest.removeprefix("sha256:")}
    size_verified = patch_size == patch_read_bytes
    patch_payload: object
    try:
        patch_payload = json.loads(patch_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        patch_payload = None
    patch_json = patch_payload if isinstance(patch_payload, dict) else {}
    schema_verified = patch_json.get("profile") == getattr(row, "patch_schema_version", None)
    patch_field_hash = _plain_hash_prefix(str(patch_json.get("field_name_hash_prefix", "")))
    patch_selector_hash = _plain_hash_prefix(str(patch_json.get("selector_hash_prefix", "")))
    expected_field_hash = _plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", "")))
    expected_selector_hash = _plain_hash_prefix(str(getattr(row, "selector_hash_prefix", "")))
    field_selector_hash_verified = (
        patch_field_hash is not None
        and patch_selector_hash is not None
        and patch_field_hash == expected_field_hash
        and patch_selector_hash == expected_selector_hash
    )
    findings: list[str] = []
    if not digest_verified:
        findings.append("patch_digest_mismatch")
    if not size_verified:
        findings.append("patch_size_mismatch")
    if not schema_verified:
        findings.append("patch_schema_mismatch")
    if not field_selector_hash_verified:
        findings.append("field_selector_hash_mismatch")
    verification_status = (
        "verified_selector_patch_artifact"
        if digest_verified and size_verified and schema_verified and field_selector_hash_verified
        else "blocked_selector_patch_artifact_verification_failed"
    )
    return _selector_patch_artifact_verification_summary(
        row,
        verification_status=verification_status,
        patch_read_bytes=patch_read_bytes,
        max_patch_bytes=max_patch_bytes,
        digest_verified=digest_verified,
        size_verified=size_verified,
        schema_verified=schema_verified,
        field_selector_hash_verified=field_selector_hash_verified,
        findings=findings,
        patch_profile=_low_cardinality_value(patch_json.get("profile"), fallback="missing"),
        patch_operation_count=_selector_patch_operation_count(patch_json),
        computed_digest_prefix=_digest_hash_prefix(computed_digest),
    )


def _selector_patch_artifact_verification_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    verification_status: str,
    patch_read_bytes: int,
    max_patch_bytes: int,
    digest_verified: bool,
    size_verified: bool,
    schema_verified: bool,
    field_selector_hash_verified: bool,
    findings: list[str],
    patch_profile: str = "not_read",
    patch_operation_count: int = 0,
    computed_digest_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-artifact-verification-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "computed_digest_prefix": computed_digest_prefix,
        "verification_status": verification_status,
        "patch_status": getattr(row, "patch_status", None),
        "patch_profile": patch_profile,
        "patch_read_bytes": patch_read_bytes,
        "max_patch_bytes": max_patch_bytes,
        "patch_operation_count": patch_operation_count,
        "digest_verified": digest_verified,
        "size_verified": size_verified,
        "schema_verified": schema_verified,
        "field_selector_hash_verified": field_selector_hash_verified,
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "findings": findings,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "selector_update_written": False,
        "crawler_updated": False,
        "next_required_step": (
            "review_and_apply_selector_patch_to_crawler_schema"
            if verification_status == "verified_selector_patch_artifact"
            else "resolve_selector_patch_artifact_verification_failure"
        ),
    }


def _selector_patch_operation_count(patch_json: dict[str, object]) -> int:
    operations = patch_json.get("operations")
    if isinstance(operations, list):
        return len(operations)
    if isinstance(patch_json.get("selector_patch"), dict):
        return 1
    return 0


def _apply_selector_patch_artifact_to_crawler(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
    *,
    max_patch_bytes: int,
) -> dict[str, object]:
    if getattr(row, "verification_status", None) != "verified_selector_patch_artifact":
        return _selector_patch_application_summary(
            row,
            application_status="blocked_selector_patch_artifact_not_verified",
            max_patch_bytes=max_patch_bytes,
            previous_schema_hash_prefix=_schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
            updated_schema_hash_prefix=_schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
            applied_operation_count=0,
            findings=["selector_patch_artifact_not_verified"],
        )
    if getattr(row, "patch_status", None) not in {
        "selector_patch_artifact_verified",
        "selector_patch_applied_to_crawler_schema",
    }:
        return _selector_patch_application_summary(
            row,
            application_status="blocked_selector_patch_status_not_verified",
            max_patch_bytes=max_patch_bytes,
            previous_schema_hash_prefix=_schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
            updated_schema_hash_prefix=_schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
            applied_operation_count=0,
            findings=["selector_patch_status_not_verified"],
        )
    patch_json = _read_selector_patch_artifact_json(row, max_patch_bytes=max_patch_bytes)
    application = _apply_selector_patch_json_to_field_schema(
        getattr(crawler, "field_schema_json", None),
        patch_json,
        field_name_hash_prefix=_plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", ""))),
        selector_hash_prefix=_plain_hash_prefix(str(getattr(row, "selector_hash_prefix", ""))),
        patch_artifact_id=getattr(row, "id", None),
    )
    if application["application_status"] == "applied_selector_patch_to_crawler_schema":
        crawler.field_schema_json = application["field_schema_json"]
    summary = _selector_patch_application_summary(
        row,
        application_status=str(application["application_status"]),
        max_patch_bytes=max_patch_bytes,
        previous_schema_hash_prefix=application.get("previous_schema_hash_prefix"),
        updated_schema_hash_prefix=application.get("updated_schema_hash_prefix"),
        applied_operation_count=int(application.get("applied_operation_count", 0) or 0),
        findings=list(application.get("findings", [])),
        selector_version_hash_prefix=application.get("selector_version_hash_prefix"),
    )
    rollback_private = application.get("rollback_private_json")
    if isinstance(rollback_private, dict):
        summary["rollback_private_json"] = rollback_private
    return summary


def _read_selector_patch_artifact_json(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    max_patch_bytes: int,
) -> dict[str, object]:
    patch_size = _optional_non_negative_row_int(getattr(row, "patch_size_bytes", None)) or 0
    if patch_size > max_patch_bytes:
        return {}
    storage = build_artifact_storage()
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise ValueError("artifact storage backend must implement get_bytes")
    patch_bytes = get_bytes(str(getattr(row, "patch_storage_key", "")))
    if len(patch_bytes) > max_patch_bytes:
        return {}
    try:
        patch_payload = json.loads(patch_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return patch_payload if isinstance(patch_payload, dict) else {}


def _apply_selector_patch_json_to_field_schema(
    field_schema: object,
    patch_json: dict[str, object],
    *,
    field_name_hash_prefix: str | None,
    selector_hash_prefix: str | None,
    patch_artifact_id: object,
) -> dict[str, object]:
    previous_schema = field_schema if isinstance(field_schema, dict) else {}
    previous_schema_hash = _schema_hash_prefix(previous_schema)
    updated_schema = json.loads(json.dumps(previous_schema, sort_keys=True, ensure_ascii=True))
    operations = _selector_patch_operations(patch_json)
    if not operations:
        return {
            "application_status": "blocked_selector_patch_has_no_operations",
            "field_schema_json": previous_schema,
            "previous_schema_hash_prefix": previous_schema_hash,
            "updated_schema_hash_prefix": previous_schema_hash,
            "applied_operation_count": 0,
            "findings": ["selector_patch_has_no_operations"],
        }
    applied_count = 0
    findings: list[str] = []
    for operation in operations:
        if _low_cardinality_value(operation.get("op"), fallback="replace_selector") not in {
            "replace_selector",
            "set_selector",
            "update_selector",
        }:
            findings.append("unsupported_selector_patch_operation")
            continue
        selector = operation.get("selector") or operation.get("css_selector") or operation.get("css")
        if not isinstance(selector, str) or not selector.strip():
            findings.append("missing_selector")
            continue
        selector_text = selector.strip()
        field_name = _selector_patch_field_name(updated_schema, operation, field_name_hash_prefix=field_name_hash_prefix)
        if field_name is None:
            findings.append("field_not_found_for_selector_patch")
            continue
        _set_selector_for_field(updated_schema, field_name=field_name, selector=selector_text)
        applied_count += 1
    if applied_count < 1:
        return {
            "application_status": "blocked_selector_patch_no_applicable_operations",
            "field_schema_json": previous_schema,
            "previous_schema_hash_prefix": previous_schema_hash,
            "updated_schema_hash_prefix": previous_schema_hash,
            "applied_operation_count": 0,
            "findings": findings or ["selector_patch_no_applicable_operations"],
        }
    selector_version = str(
        patch_json.get("selector_version")
        or patch_json.get("new_selector_version")
        or f"selector-patch-{patch_artifact_id}"
    )
    updated_schema["selector_version"] = selector_version
    updated_schema["selector_patch_last_applied"] = {
        "profile": "generated-site-crawler-selector-patch-application-summary-v1",
        "patch_artifact_id": patch_artifact_id,
        "field_name_hash_prefix": field_name_hash_prefix,
        "selector_hash_prefix": selector_hash_prefix,
        "applied_operation_count": applied_count,
        "raw_selector_stored_in_schema": True,
        "raw_selector_returned": False,
    }
    updated_schema_hash = _schema_hash_prefix(updated_schema)
    return {
        "application_status": "applied_selector_patch_to_crawler_schema",
        "field_schema_json": updated_schema,
        "previous_schema_hash_prefix": previous_schema_hash,
        "updated_schema_hash_prefix": updated_schema_hash,
        "selector_version_hash_prefix": _stable_hash_prefix(selector_version),
        "applied_operation_count": applied_count,
        "findings": findings,
        "rollback_private_json": {
            "profile": "generated-site-crawler-selector-patch-private-rollback-snapshot-v1",
            "previous_field_schema_json": previous_schema,
            "previous_schema_hash_prefix": previous_schema_hash,
            "updated_schema_hash_prefix": updated_schema_hash,
            "raw_selector_may_be_stored": True,
            "raw_selector_returned": False,
        },
    }


def _selector_patch_operations(patch_json: dict[str, object]) -> list[dict[str, object]]:
    operations = patch_json.get("operations")
    if isinstance(operations, list):
        return [item for item in operations if isinstance(item, dict)][:20]
    selector_patch = patch_json.get("selector_patch")
    if isinstance(selector_patch, dict):
        return [selector_patch]
    return []


def _selector_patch_field_name(
    field_schema: dict[str, object],
    operation: dict[str, object],
    *,
    field_name_hash_prefix: str | None,
) -> str | None:
    explicit = operation.get("field_name") or operation.get("name") or operation.get("field")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    operation_hash = _plain_hash_prefix(str(operation.get("field_name_hash_prefix", ""))) or field_name_hash_prefix
    if operation_hash is None:
        return None
    for field in _frontier_payload_schema_fields(field_schema):
        field_name = field.get("name", "")
        if _stable_hash_prefix(field_name) == operation_hash:
            return field_name
    return None


def _set_selector_for_field(field_schema: dict[str, object], *, field_name: str, selector: str) -> None:
    selectors = field_schema.get("selectors")
    if not isinstance(selectors, dict):
        selectors = {}
        field_schema["selectors"] = selectors
    selectors[field_name] = selector
    fields = field_schema.get("fields")
    if isinstance(fields, list):
        for item in fields:
            if isinstance(item, dict) and item.get("name") == field_name:
                item["selector"] = selector
    elif isinstance(fields, dict):
        item = fields.get(field_name)
        if isinstance(item, dict):
            item["selector"] = selector
        elif isinstance(item, str):
            fields[field_name] = {"name": field_name, "selector": selector}


def _selector_patch_application_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    application_status: str,
    max_patch_bytes: int,
    previous_schema_hash_prefix: object,
    updated_schema_hash_prefix: object,
    applied_operation_count: int,
    findings: list[str],
    selector_version_hash_prefix: object | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-application-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "verification_status": getattr(row, "verification_status", None),
        "patch_status": getattr(row, "patch_status", None),
        "application_status": application_status,
        "max_patch_bytes": max_patch_bytes,
        "field_name_hash_prefix": getattr(row, "field_name_hash_prefix", None),
        "selector_hash_prefix": getattr(row, "selector_hash_prefix", None),
        "previous_schema_hash_prefix": previous_schema_hash_prefix,
        "updated_schema_hash_prefix": updated_schema_hash_prefix,
        "selector_version_hash_prefix": selector_version_hash_prefix,
        "applied_operation_count": applied_operation_count,
        "findings": findings,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "crawler_updated": application_status == "applied_selector_patch_to_crawler_schema",
        "rollback_evidence_recorded": application_status == "applied_selector_patch_to_crawler_schema",
        "next_required_step": (
            "run_selector_patch_post_apply_trial"
            if application_status == "applied_selector_patch_to_crawler_schema"
            else "resolve_selector_patch_application_failure"
        ),
    }


def _selector_patch_public_application_json(application: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in application.items() if key != "rollback_private_json"}


def _post_apply_selector_patch_schema_trial(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
    *,
    max_patch_bytes: int,
) -> dict[str, object]:
    if getattr(row, "application_status", None) != "applied_selector_patch_to_crawler_schema":
        return _selector_patch_post_apply_trial_summary(
            row,
            post_apply_trial_status="blocked_selector_patch_not_applied",
            max_patch_bytes=max_patch_bytes,
            checked_operation_count=0,
            matched_operation_count=0,
            findings=["selector_patch_not_applied"],
        )
    patch_json = _read_selector_patch_artifact_json(row, max_patch_bytes=max_patch_bytes)
    operations = _selector_patch_operations(patch_json)
    if not operations:
        return _selector_patch_post_apply_trial_summary(
            row,
            post_apply_trial_status="blocked_selector_patch_has_no_operations",
            max_patch_bytes=max_patch_bytes,
            checked_operation_count=0,
            matched_operation_count=0,
            findings=["selector_patch_has_no_operations"],
        )
    field_schema = getattr(crawler, "field_schema_json", None)
    checked_count = 0
    matched_count = 0
    findings: list[str] = []
    field_profiles: list[dict[str, object]] = []
    for operation in operations[:20]:
        selector = operation.get("selector") or operation.get("css_selector") or operation.get("css")
        if not isinstance(selector, str) or not selector.strip():
            findings.append("missing_selector")
            continue
        field_name = _selector_patch_field_name(
            field_schema if isinstance(field_schema, dict) else {},
            operation,
            field_name_hash_prefix=_plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", ""))),
        )
        if field_name is None:
            findings.append("field_not_found_for_post_apply_trial")
            continue
        checked_count += 1
        expected_selector_hash = _stable_hash_prefix(selector.strip())
        current_selector = _current_selector_for_schema_field(field_schema, field_name=field_name)
        current_selector_hash = _stable_hash_prefix(current_selector) if current_selector else None
        matched = expected_selector_hash == current_selector_hash
        if matched:
            matched_count += 1
        else:
            findings.append("selector_hash_mismatch_after_apply")
        field_profiles.append(
            {
                "field_name_hash_prefix": _stable_hash_prefix(field_name),
                "expected_selector_hash_prefix": expected_selector_hash,
                "current_selector_hash_prefix": current_selector_hash,
                "selector_hash_matched": matched,
            }
        )
    post_apply_trial_status = (
        "post_apply_schema_trial_passed"
        if checked_count > 0 and matched_count == checked_count
        else "post_apply_schema_trial_failed"
    )
    return _selector_patch_post_apply_trial_summary(
        row,
        post_apply_trial_status=post_apply_trial_status,
        max_patch_bytes=max_patch_bytes,
        checked_operation_count=checked_count,
        matched_operation_count=matched_count,
        findings=findings,
        field_profiles=field_profiles,
        crawler_schema_hash_prefix=_schema_hash_prefix(field_schema),
    )


def _current_selector_for_schema_field(field_schema: object, *, field_name: str) -> str:
    if not isinstance(field_schema, dict):
        return ""
    selector = _selector_for_field_name(field_name, field_schema.get("selectors"))
    if selector:
        return selector
    for candidate in _frontier_payload_schema_fields(field_schema):
        if candidate.get("name") == field_name:
            return candidate.get("selector", "")
    return ""


def _selector_patch_post_apply_trial_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    post_apply_trial_status: str,
    max_patch_bytes: int,
    checked_operation_count: int,
    matched_operation_count: int,
    findings: list[str],
    field_profiles: list[dict[str, object]] | None = None,
    crawler_schema_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-post-apply-schema-trial-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": post_apply_trial_status,
        "max_patch_bytes": max_patch_bytes,
        "checked_operation_count": checked_operation_count,
        "matched_operation_count": matched_operation_count,
        "field_profiles": field_profiles or [],
        "crawler_schema_hash_prefix": crawler_schema_hash_prefix,
        "findings": findings,
        "source_dom_trial_run": False,
        "live_payload_trial_run": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "auto_promotes_script": False,
        "rollback_controller": False,
        "next_required_step": (
            "review_selector_patch_for_promotion"
            if post_apply_trial_status == "post_apply_schema_trial_passed"
            else "resolve_post_apply_selector_patch_trial_failure"
        ),
    }


def _post_apply_selector_patch_source_trial(
    db: Session,
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
    payload_rows: list[GeneratedSiteCrawlerPayload],
    *,
    max_source_bytes: int,
    max_patch_bytes: int,
    min_success_rate: float,
) -> dict[str, object]:
    if getattr(row, "post_apply_trial_status", None) != "post_apply_schema_trial_passed":
        return _selector_patch_post_apply_source_trial_summary(
            row,
            post_apply_source_trial_status="blocked_schema_post_apply_trial_not_passed",
            max_source_bytes=max_source_bytes,
            max_patch_bytes=max_patch_bytes,
            min_success_rate=min_success_rate,
            sampled_payload_count=len(payload_rows),
            findings=["schema_post_apply_trial_not_passed"],
        )
    patch_json = _read_selector_patch_artifact_json(row, max_patch_bytes=max_patch_bytes)
    operations = _selector_patch_operations(patch_json)
    if not operations:
        return _selector_patch_post_apply_source_trial_summary(
            row,
            post_apply_source_trial_status="blocked_selector_patch_has_no_operations",
            max_source_bytes=max_source_bytes,
            max_patch_bytes=max_patch_bytes,
            min_success_rate=min_success_rate,
            sampled_payload_count=len(payload_rows),
            findings=["selector_patch_has_no_operations"],
        )
    field_schema = getattr(crawler, "field_schema_json", None)
    selector_candidates: list[dict[str, object]] = []
    findings: list[str] = []
    for operation in operations[:20]:
        selector = operation.get("selector") or operation.get("css_selector") or operation.get("css")
        if not isinstance(selector, str) or not selector.strip():
            findings.append("missing_selector")
            continue
        field_name = _selector_patch_field_name(
            field_schema if isinstance(field_schema, dict) else {},
            operation,
            field_name_hash_prefix=_plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", ""))),
        )
        field_hash = _stable_hash_prefix(field_name) if field_name else getattr(row, "field_name_hash_prefix", None)
        selector_candidates.append(
            {
                "selector": selector.strip(),
                "selector_hash_prefix": _stable_hash_prefix(selector.strip()),
                "candidate_strategy": "post_apply_patch_selector",
                "field_name_hash_prefix": field_hash,
            }
        )
        if field_name is None:
            findings.append("field_not_found_for_post_apply_source_trial")
    if not selector_candidates:
        return _selector_patch_post_apply_source_trial_summary(
            row,
            post_apply_source_trial_status="blocked_no_selector_candidates",
            max_source_bytes=max_source_bytes,
            max_patch_bytes=max_patch_bytes,
            min_success_rate=min_success_rate,
            sampled_payload_count=len(payload_rows),
            findings=findings or ["no_selector_candidates"],
        )
    evidence = _selector_drift_candidate_selector_trial_evidence(
        db,
        payload_rows,
        selector_candidates=selector_candidates,
        source_byte_limit=max_source_bytes,
    )
    candidate_profiles = []
    for index, profile in enumerate(evidence.get("candidate_profiles", [])):
        if not isinstance(profile, dict):
            continue
        candidate = selector_candidates[index] if index < len(selector_candidates) else {}
        compact_profile = dict(profile)
        compact_profile["field_name_hash_prefix"] = candidate.get("field_name_hash_prefix")
        candidate_profiles.append(compact_profile)
    failed_profiles = [
        profile
        for profile in candidate_profiles
        if float(profile.get("candidate_success_rate") or 0.0) < min_success_rate
    ]
    if _non_negative_int(evidence.get("source_artifact_read_count")) <= 0:
        status = "insufficient_source_artifact_evidence"
        findings.append("no_source_artifact_read")
    elif failed_profiles:
        status = "post_apply_source_dom_trial_failed"
        findings.append("selector_source_success_rate_below_threshold")
    else:
        status = "post_apply_source_dom_trial_passed"
    return _selector_patch_post_apply_source_trial_summary(
        row,
        post_apply_source_trial_status=status,
        max_source_bytes=max_source_bytes,
        max_patch_bytes=max_patch_bytes,
        min_success_rate=min_success_rate,
        sampled_payload_count=len(payload_rows),
        source_evidence={key: value for key, value in evidence.items() if key != "candidate_profiles"},
        candidate_profiles=candidate_profiles,
        findings=findings,
        crawler_schema_hash_prefix=_schema_hash_prefix(field_schema),
    )


def _selector_patch_post_apply_source_trial_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    post_apply_source_trial_status: str,
    max_source_bytes: int,
    max_patch_bytes: int,
    min_success_rate: float,
    sampled_payload_count: int,
    findings: list[str],
    source_evidence: dict[str, object] | None = None,
    candidate_profiles: list[dict[str, object]] | None = None,
    crawler_schema_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-post-apply-source-dom-trial-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
        "post_apply_source_trial_status": post_apply_source_trial_status,
        "sampled_payload_count": sampled_payload_count,
        "max_source_bytes": max_source_bytes,
        "max_patch_bytes": max_patch_bytes,
        "min_success_rate": min_success_rate,
        "candidate_profiles": candidate_profiles or [],
        "source_evidence": source_evidence or {},
        "crawler_schema_hash_prefix": crawler_schema_hash_prefix,
        "findings": findings,
        "payload_body_read": False,
        "source_capture_bytes_read": True,
        "source_dom_trial_run": post_apply_source_trial_status
        in {"post_apply_source_dom_trial_passed", "post_apply_source_dom_trial_failed"},
        "live_payload_trial_run": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "auto_promotes_script": False,
        "rollback_controller": False,
        "next_required_step": (
            "review_selector_patch_for_promotion"
            if post_apply_source_trial_status == "post_apply_source_dom_trial_passed"
            else "resolve_post_apply_source_selector_trial_failure"
        ),
    }


def _post_apply_selector_patch_live_payload_trial(
    db: Session,
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
    payload_rows: list[GeneratedSiteCrawlerPayload],
    *,
    max_source_bytes: int,
    max_text_chars: int,
    min_field_coverage_ratio: float,
) -> dict[str, object]:
    if getattr(row, "post_apply_source_trial_status", None) != "post_apply_source_dom_trial_passed":
        return _selector_patch_post_apply_live_payload_trial_summary(
            row,
            post_apply_live_trial_status="blocked_source_dom_post_apply_trial_not_passed",
            max_source_bytes=max_source_bytes,
            max_text_chars=max_text_chars,
            min_field_coverage_ratio=min_field_coverage_ratio,
            sampled_payload_count=len(payload_rows),
            findings=["source_dom_post_apply_trial_not_passed"],
        )
    source_profiles: list[dict[str, object]] = []
    source_candidate_count = 0
    source_artifact_read_count = 0
    source_artifact_missing_count = 0
    source_storage_path_missing_count = 0
    source_artifact_too_large_count = 0
    source_artifact_read_error_count = 0
    source_bytes_read = 0
    matched_field_count_total = 0
    field_count_total = 0
    payload_size_bytes_total = 0
    coverage_values: list[float] = []
    findings: list[str] = []
    seen_sources: set[tuple[str, int]] = set()
    storage = None
    for payload_row in payload_rows:
        capture_kind = getattr(payload_row, "source_capture_kind", None)
        capture_id = getattr(payload_row, "source_capture_id", None)
        if not isinstance(capture_kind, str) or not isinstance(capture_id, int) or isinstance(capture_id, bool):
            continue
        source_key = (capture_kind, capture_id)
        if source_key in seen_sources:
            continue
        seen_sources.add(source_key)
        source_candidate_count += 1
        artifact = _source_capture_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
        if artifact is None:
            source_artifact_missing_count += 1
            continue
        storage_path = getattr(artifact, "storage_path", None)
        if not isinstance(storage_path, str) or not storage_path.strip():
            source_storage_path_missing_count += 1
            continue
        source_size = getattr(artifact, "size_bytes", None)
        if isinstance(source_size, int) and source_size > max_source_bytes:
            source_artifact_too_large_count += 1
            continue
        if storage is None:
            storage = build_artifact_storage()
        get_bytes = getattr(storage, "get_bytes", None)
        if not callable(get_bytes):
            source_artifact_read_error_count += 1
            continue
        try:
            source_bytes = get_bytes(storage_path)
        except Exception:
            source_artifact_read_error_count += 1
            continue
        if len(source_bytes) > max_source_bytes:
            source_artifact_too_large_count += 1
            continue
        source_artifact_read_count += 1
        source_bytes_read += len(source_bytes)
        source_digest = "sha256:" + hashlib.sha256(source_bytes).hexdigest()
        extracted = _frontier_capture_useful_payload(
            source_bytes,
            crawler=crawler,
            capture_kind=capture_kind,
            capture_id=capture_id,
            source_digest=source_digest,
            max_text_chars=max_text_chars,
        )
        field_count = _non_negative_int(extracted.get("field_count"))
        matched_field_count = _non_negative_int(extracted.get("matched_field_count"))
        field_count_total += field_count
        matched_field_count_total += matched_field_count
        coverage = _optional_row_ratio(extracted.get("field_coverage_ratio"))
        if coverage is not None:
            coverage_values.append(coverage)
        payload_size_bytes = len(extracted.get("payload", b"") if isinstance(extracted.get("payload"), bytes) else b"")
        payload_size_bytes_total += payload_size_bytes
        source_profiles.append(
            {
                "source_capture_kind": _low_cardinality_value(capture_kind, fallback="unknown"),
                "source_capture_id": capture_id,
                "source_digest_prefix": source_digest.removeprefix("sha256:")[:16],
                "extractor_profile": _low_cardinality_value(extracted.get("profile"), fallback="unknown"),
                "payload_size_bytes": payload_size_bytes,
                "text_char_count": _non_negative_int(extracted.get("text_char_count")),
                "field_count": field_count,
                "matched_field_count": matched_field_count,
                "field_coverage_ratio": coverage,
                "field_profiles": _compact_extracted_field_evidence(extracted.get("field_evidence")),
                "truncated": extracted.get("truncated") is True,
                "payload_body_returned": False,
                "raw_field_values_returned": False,
            }
        )
    if source_artifact_read_count <= 0:
        status = "insufficient_source_artifact_evidence"
        findings.append("no_source_artifact_read")
    elif not coverage_values:
        status = "post_apply_live_payload_trial_failed"
        findings.append("no_schema_guided_field_coverage")
    elif min(coverage_values) < min_field_coverage_ratio:
        status = "post_apply_live_payload_trial_failed"
        findings.append("field_coverage_below_threshold")
    else:
        status = "post_apply_live_payload_trial_passed"
    return _selector_patch_post_apply_live_payload_trial_summary(
        row,
        post_apply_live_trial_status=status,
        max_source_bytes=max_source_bytes,
        max_text_chars=max_text_chars,
        min_field_coverage_ratio=min_field_coverage_ratio,
        sampled_payload_count=len(payload_rows),
        source_candidate_count=source_candidate_count,
        source_artifact_read_count=source_artifact_read_count,
        source_artifact_missing_count=source_artifact_missing_count,
        source_storage_path_missing_count=source_storage_path_missing_count,
        source_artifact_too_large_count=source_artifact_too_large_count,
        source_artifact_read_error_count=source_artifact_read_error_count,
        source_bytes_read=source_bytes_read,
        extracted_payload_count=len(source_profiles),
        field_count_total=field_count_total,
        matched_field_count_total=matched_field_count_total,
        min_field_coverage_ratio_observed=min(coverage_values) if coverage_values else None,
        payload_size_bytes_total=payload_size_bytes_total,
        source_profiles=source_profiles,
        findings=findings,
        crawler_schema_hash_prefix=_schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
    )


def _compact_extracted_field_evidence(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    profiles: list[dict[str, object]] = []
    for item in value[:50]:
        if not isinstance(item, dict):
            continue
        profiles.append(
            {
                "field_name_hash_prefix": _plain_hash_prefix(str(item.get("field_name_hash_prefix", ""))),
                "selector_hash_prefix": _plain_hash_prefix(str(item.get("selector_hash_prefix", ""))),
                "present": item.get("present") is True,
                "value_digest_prefix": _digest_hash_prefix(str(item.get("value_digest_prefix", ""))),
                "value_length_bucket": _low_cardinality_value(item.get("value_length_bucket"), fallback="unknown"),
            }
        )
    return profiles


def _selector_patch_post_apply_live_payload_trial_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    post_apply_live_trial_status: str,
    max_source_bytes: int,
    max_text_chars: int,
    min_field_coverage_ratio: float,
    sampled_payload_count: int,
    source_candidate_count: int = 0,
    source_artifact_read_count: int = 0,
    source_artifact_missing_count: int = 0,
    source_storage_path_missing_count: int = 0,
    source_artifact_too_large_count: int = 0,
    source_artifact_read_error_count: int = 0,
    source_bytes_read: int = 0,
    extracted_payload_count: int = 0,
    field_count_total: int = 0,
    matched_field_count_total: int = 0,
    min_field_coverage_ratio_observed: float | None = None,
    payload_size_bytes_total: int = 0,
    source_profiles: list[dict[str, object]] | None = None,
    findings: list[str] | None = None,
    crawler_schema_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-post-apply-live-payload-trial-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
        "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
        "post_apply_live_trial_status": post_apply_live_trial_status,
        "sampled_payload_count": sampled_payload_count,
        "source_candidate_count": source_candidate_count,
        "source_artifact_read_count": source_artifact_read_count,
        "source_artifact_missing_count": source_artifact_missing_count,
        "source_storage_path_missing_count": source_storage_path_missing_count,
        "source_artifact_too_large_count": source_artifact_too_large_count,
        "source_artifact_read_error_count": source_artifact_read_error_count,
        "source_bytes_read": source_bytes_read,
        "extracted_payload_count": extracted_payload_count,
        "field_count_total": field_count_total,
        "matched_field_count_total": matched_field_count_total,
        "min_field_coverage_ratio": min_field_coverage_ratio,
        "min_field_coverage_ratio_observed": min_field_coverage_ratio_observed,
        "payload_size_bytes_total": payload_size_bytes_total,
        "max_source_bytes": max_source_bytes,
        "max_text_chars": max_text_chars,
        "source_profiles": source_profiles or [],
        "crawler_schema_hash_prefix": crawler_schema_hash_prefix,
        "findings": findings or [],
        "payload_extraction_dry_run": True,
        "payload_writer_called": False,
        "payload_body_returned": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "raw_field_value_returned": False,
        "raw_dom_returned": False,
        "auto_promotes_script": False,
        "rollback_controller": False,
        "next_required_step": (
            "review_selector_patch_for_promotion"
            if post_apply_live_trial_status == "post_apply_live_payload_trial_passed"
            else "resolve_post_apply_live_payload_trial_failure"
        ),
    }


def _selector_patch_promotion_review_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    *,
    decision: str,
    reviewer_id: str,
    review_note: str | None,
) -> dict[str, object]:
    findings: list[str] = []
    if decision == "approve" and getattr(row, "post_apply_live_trial_status", None) != "post_apply_live_payload_trial_passed":
        promotion_status = "blocked_live_payload_trial_not_passed"
        findings.append("live_payload_trial_not_passed")
    elif decision == "approve":
        promotion_status = "approved_for_selector_patch_promotion"
    elif decision == "reject":
        promotion_status = "rejected_selector_patch_promotion"
    else:
        promotion_status = "selector_patch_needs_repair"
    return {
        "profile": "generated-site-crawler-selector-patch-promotion-review-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "decision": decision,
        "promotion_status": promotion_status,
        "reviewer_id_hash_prefix": _stable_hash_prefix(reviewer_id),
        "review_note_hash_prefix": _stable_hash_prefix(review_note) if review_note else None,
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
        "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
        "post_apply_live_trial_status": getattr(row, "post_apply_live_trial_status", None),
        "selector_patch_promoted": promotion_status == "approved_for_selector_patch_promotion",
        "crawler_schema_already_updated": getattr(row, "application_status", None)
        == "applied_selector_patch_to_crawler_schema",
        "findings": findings,
        "reviewer_id_returned": False,
        "review_note_returned": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "auto_promotes_script": False,
        "rollback_controller": False,
        "next_required_step": (
            "monitor_promoted_selector_patch"
            if promotion_status == "approved_for_selector_patch_promotion"
            else "resolve_selector_patch_promotion_review"
        ),
    }


def _removed_selector_patch_base_limitations() -> list[str]:
    return [
        "generated_site_crawler_selector_patch_artifact_ledger_removed",
        "payload_body_not_read",
        "source_capture_bytes_not_read",
        "raw_selectors_not_returned",
        "patch_storage_key_not_returned",
        "raw_urls_not_returned",
        "raw_field_values_not_returned",
    ]


def _removed_selector_patch_holdout_profile(
    *,
    site_crawler_id: int,
    generated_run_id_filter: int | None,
    limit: int,
    min_holdout_payload_count: int,
    max_rejected_payload_rate: float,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HOLDOUT_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "generated_run_id_filter": generated_run_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "sampled_payload_count": 0,
        "payload_truncated": False,
        "holdout_status": "skipped_removed_ledger",
        "holdout_status_counts": {},
        "quality_alert_summary": None,
        "thresholds": {
            "min_holdout_payload_count": min_holdout_payload_count,
            "max_rejected_payload_rate": max_rejected_payload_rate,
        },
        "patch_profiles": [],
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "experiment_policy": {
            "read_model": "removed_selector_patch_artifact_ledger",
            "shadow_evaluation": False,
            "holdout_evaluation": False,
            "ab_traffic_mutation": False,
            "payload_body_read": False,
            "source_capture_bytes_read": False,
            "automatic_promotion": False,
            "automatic_rollback": False,
            "raw_selector_returned": False,
            "patch_storage_key_returned": False,
            "raw_url_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_holdout_profile_skipped",
            "not_ab_traffic_router",
            "not_shadow_payload_replayer",
            "not_holdout_dataset_store",
            "not_auto_script_promotion",
            "not_rollback_controller",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_auto_promotion_result(
    *,
    site_crawler_id: int,
    apply: bool,
    holdout: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_AUTO_PROMOTION_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "generated_run_id_filter": holdout.get("generated_run_id_filter"),
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "promoted_patch_artifact_count": 0,
        "candidate_patch_profile": None,
        "promotion": None,
        "holdout_summary": {
            "holdout_status": holdout.get("holdout_status"),
            "holdout_status_counts": holdout.get("holdout_status_counts"),
            "patch_artifact_count": holdout.get("patch_artifact_count"),
            "sampled_payload_count": holdout.get("sampled_payload_count"),
            "quality_alert_summary": holdout.get("quality_alert_summary"),
            "thresholds": holdout.get("thresholds"),
        },
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "promotion_policy": {
            "requires_holdout_ready": True,
            "requires_live_payload_trial_passed": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "automatic_promotion_controller": False,
            "ab_traffic_mutation": False,
            "shadow_payload_replay": False,
            "payload_body_read": False,
            "source_capture_bytes_read": False,
            "reviewer_id_returned": False,
            "review_note_returned": False,
            "raw_selector_returned": False,
            "patch_storage_key_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_auto_promotion_skipped",
            "explicit_apply_required",
            "not_ab_traffic_router",
            "not_shadow_payload_replayer",
            "not_script_registry_promotion",
            "reviewer_id_not_returned",
            "review_note_not_returned",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_registry_promotion_result(
    *,
    site_crawler_id: int,
    patch_artifact_id_filter: int | None,
    limit: int,
    apply: bool,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_REGISTRY_PROMOTION_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "patch_artifact_id_filter": patch_artifact_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "registry_updated_count": 0,
        "candidate_patch_profile": None,
        "crawler_registry_summary": None,
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "registry_promotion_policy": {
            "requires_selector_patch_promoted": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "writes_crawler_metadata": False,
            "updates_script_registry": False,
            "updates_script_source": False,
            "changes_deployment_status": False,
            "changes_schedule_status": False,
            "payload_body_read": False,
            "raw_selector_returned": False,
            "patch_storage_key_returned": False,
            "raw_url_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_registry_promotion_skipped",
            "explicit_apply_required",
            "not_script_registry_promotion",
            "not_script_source_update",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_script_registry_activation_result(
    *,
    site_crawler_id: int,
    patch_artifact_id_filter: int | None,
    limit: int,
    apply: bool,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCRIPT_REGISTRY_ACTIVATION_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "script_id": None,
        "patch_artifact_id_filter": patch_artifact_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "script_registry_updated_count": 0,
        "candidate_patch_profile": None,
        "registry_checkpoint_match": False,
        "activation": None,
        "script_registry_summary": None,
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "script_registry_activation_policy": {
            "requires_selector_patch_promoted": True,
            "requires_registry_metadata_checkpoint": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "updates_script_registry": False,
            "updates_script_source": False,
            "changes_crawler_deployment_status": False,
            "changes_crawler_schedule_status": False,
            "payload_body_read": False,
            "raw_selector_returned": False,
            "raw_script_path_returned": False,
            "patch_storage_key_returned": False,
            "raw_url_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_script_registry_activation_skipped",
            "explicit_apply_required",
            "raw_script_path_not_returned",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_deployment_rollout_result(
    *,
    site_crawler_id: int,
    patch_artifact_id_filter: int | None,
    limit: int,
    apply: bool,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_DEPLOYMENT_ROLLOUT_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "script_id": None,
        "patch_artifact_id_filter": patch_artifact_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "deployment_updated_count": 0,
        "candidate_patch_profile": None,
        "registry_checkpoint_match": False,
        "script_active": False,
        "rollout": None,
        "crawler_deployment_summary": None,
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "deployment_rollout_policy": {
            "requires_selector_patch_promoted": True,
            "requires_registry_metadata_checkpoint": True,
            "requires_script_registry_active": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "changes_crawler_deployment_status": False,
            "changes_crawler_schedule_status": False,
            "updates_script_source": False,
            "starts_worker_process": False,
            "calls_external_deployer": False,
            "payload_body_read": False,
            "raw_selector_returned": False,
            "raw_script_path_returned": False,
            "patch_storage_key_returned": False,
            "raw_url_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_deployment_rollout_skipped",
            "explicit_apply_required",
            "raw_script_path_not_returned",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_schedule_activation_result(
    *,
    site_crawler_id: int,
    patch_artifact_id_filter: int | None,
    limit: int,
    apply: bool,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_ACTIVATION_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "script_id": None,
        "patch_artifact_id_filter": patch_artifact_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "schedule_updated_count": 0,
        "candidate_patch_profile": None,
        "registry_checkpoint_match": False,
        "script_active": False,
        "deployment_status_deployed": False,
        "activation": None,
        "crawler_schedule_summary": None,
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "schedule_activation_policy": {
            "requires_selector_patch_promoted": True,
            "requires_registry_metadata_checkpoint": True,
            "requires_script_registry_active": True,
            "requires_deployment_status_deployed": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "changes_crawler_schedule_status": False,
            "enqueues_schedule_request": False,
            "claims_worker_request": False,
            "starts_worker_process": False,
            "executes_crawler": False,
            "updates_script_source": False,
            "payload_body_read": False,
            "raw_selector_returned": False,
            "raw_script_path_returned": False,
            "patch_storage_key_returned": False,
            "raw_url_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_schedule_activation_skipped",
            "explicit_apply_required",
            "raw_script_path_not_returned",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_schedule_request_enqueue_result(
    *,
    site_crawler_id: int,
    patch_artifact_id_filter: int | None,
    limit: int,
    apply: bool,
    requested_at: datetime,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_SCHEDULE_REQUEST_ENQUEUE_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "script_id": None,
        "patch_artifact_id_filter": patch_artifact_id_filter,
        "limit": limit,
        "patch_artifact_count": 0,
        "patch_artifacts_truncated": False,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "inserted_request_count": 0,
        "already_recorded_request_count": 0,
        "candidate_patch_profile": None,
        "registry_checkpoint_match": False,
        "script_active": False,
        "blockers": ["selector_patch_artifact_ledger_removed"],
        "request": {
            "request_status": "skipped_removed_ledger",
            "requested_at": requested_at.isoformat(),
        },
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "schedule_request_enqueue_policy": {
            "requires_selector_patch_promoted": True,
            "requires_registry_metadata_checkpoint": True,
            "requires_script_registry_active": True,
            "requires_deployment_status_deployed": True,
            "requires_schedule_status_active": True,
            "requires_next_due_at_lte_now": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "creates_automation_request": False,
            "claims_worker_request": False,
            "starts_worker_process": False,
            "executes_crawler": False,
            "advances_next_due_at": False,
            "raw_urls_returned": False,
            "raw_selector_returned": False,
            "patch_storage_key_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_schedule_request_enqueue_skipped",
            "automation_request_not_created",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _removed_selector_patch_health_rollback_result(
    *,
    site_crawler_id: int,
    generated_run_id_filter: int | None,
    limit: int,
    apply: bool,
    min_payload_count: int,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SELECTOR_DRIFT_SELECTOR_PATCH_HEALTH_ROLLBACK_PROFILE,
        "source": "removed_generated_site_crawler_selector_patch_artifact_ledger",
        "site_crawler_id": site_crawler_id,
        "generated_run_id_filter": generated_run_id_filter,
        "limit": limit,
        "apply": apply,
        "controller_decision": "skipped_removed_ledger",
        "rollback": None,
        "candidate_patch_profile": None,
        "quality_alert_summary": None,
        "min_payload_count": min_payload_count,
        "rollback_applied_count": 0,
        "ledger_table": None,
        "removed_table": "generated_site_crawler_selector_patch_artifacts",
        "removed_ledger_table_query": False,
        "controller_policy": {
            "requires_active_regression_alert": True,
            "requires_rollback_candidate": True,
            "explicit_apply_required": True,
            "dry_run_default": True,
            "crawler_field_schema_restored": False,
            "payload_body_read": False,
            "raw_selector_returned": False,
            "patch_storage_key_returned": False,
            "removed_ledger_table_query": False,
        },
        "limitations": [
            "selector_patch_health_rollback_skipped",
            "not_automatic_health_triggered_rollback",
            *_removed_selector_patch_base_limitations(),
        ],
    }


def _selector_patch_holdout_patch_profile(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    payload_rows: list[GeneratedSiteCrawlerPayload],
    *,
    min_holdout_payload_count: int,
    max_rejected_payload_rate: float,
    quality_alert_status: str,
) -> dict[str, object]:
    applied_at = getattr(row, "applied_at", None)
    holdout_payloads = [
        payload
        for payload in payload_rows
        if isinstance(getattr(payload, "created_at", None), datetime)
        and isinstance(applied_at, datetime)
        and getattr(payload, "created_at") >= applied_at
    ]
    storage_decision_counts: dict[str, int] = {}
    decision_reason_counts: dict[str, int] = {}
    selector_issue_count = 0
    schema_issue_count = 0
    for payload in holdout_payloads:
        storage_decision = _low_cardinality_value(getattr(payload, "storage_decision", None), fallback="unknown")
        decision_reason = _low_cardinality_value(getattr(payload, "decision_reason", None), fallback="unknown")
        _increment_count(storage_decision_counts, storage_decision)
        _increment_count(decision_reason_counts, decision_reason)
        if "selector" in decision_reason:
            selector_issue_count += 1
        if "schema" in decision_reason:
            schema_issue_count += 1
    holdout_count = len(holdout_payloads)
    rejected_count = storage_decision_counts.get("rejected", 0)
    rejected_rate = rejected_count / holdout_count if holdout_count else None
    findings: list[str] = []
    if not isinstance(applied_at, datetime) or getattr(row, "application_status", None) != "applied_selector_patch_to_crawler_schema":
        holdout_status = "blocked_patch_not_applied"
        findings.append("patch_not_applied")
    elif getattr(row, "post_apply_live_trial_status", None) != "post_apply_live_payload_trial_passed":
        holdout_status = "blocked_live_payload_trial_not_passed"
        findings.append("live_payload_trial_not_passed")
    elif holdout_count < min_holdout_payload_count:
        holdout_status = "needs_more_holdout_payloads"
        findings.append("holdout_payload_count_below_threshold")
    elif quality_alert_status == "critical" or (rejected_rate is not None and rejected_rate > max_rejected_payload_rate):
        holdout_status = "holdout_regression_risk"
        if quality_alert_status == "critical":
            findings.append("quality_alert_critical")
        if rejected_rate is not None and rejected_rate > max_rejected_payload_rate:
            findings.append("rejected_payload_rate_above_threshold")
    else:
        holdout_status = "holdout_ready_for_promotion_review"
    return {
        "patch_artifact_id": getattr(row, "id", None),
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(row, "selector_hash_prefix", ""))),
        "patch_status": getattr(row, "patch_status", None),
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_trial_status": getattr(row, "post_apply_trial_status", None),
        "post_apply_source_trial_status": getattr(row, "post_apply_source_trial_status", None),
        "post_apply_live_trial_status": getattr(row, "post_apply_live_trial_status", None),
        "promotion_status": getattr(row, "promotion_status", None),
        "holdout_status": holdout_status,
        "holdout_payload_count": holdout_count,
        "min_holdout_payload_count": min_holdout_payload_count,
        "storage_decision_counts": dict(sorted(storage_decision_counts.items())),
        "decision_reason_counts": dict(sorted(decision_reason_counts.items())),
        "rejected_payload_rate": rejected_rate,
        "max_rejected_payload_rate": max_rejected_payload_rate,
        "selector_issue_count": selector_issue_count,
        "schema_issue_count": schema_issue_count,
        "quality_alert_status": _low_cardinality_value(quality_alert_status, fallback="unknown"),
        "findings": findings,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
        "payload_body_read": False,
        "raw_url_returned": False,
        "next_required_step": (
            "review_selector_patch_for_promotion"
            if holdout_status == "holdout_ready_for_promotion_review"
            else "continue_selector_patch_holdout_observation"
        ),
    }


def _selector_patch_auto_promotion_candidate(holdout: dict[str, object]) -> dict[str, object] | None:
    profiles = holdout.get("patch_profiles")
    if not isinstance(profiles, list):
        return None
    for profile in profiles:
        if not isinstance(profile, dict):
            continue
        if profile.get("holdout_status") != "holdout_ready_for_promotion_review":
            continue
        if profile.get("promotion_status") == "approved_for_selector_patch_promotion":
            continue
        return profile
    return None


def _selector_patch_registry_promotion_candidate(
    rows: list[GeneratedSiteCrawlerSelectorPatchArtifact],
) -> GeneratedSiteCrawlerSelectorPatchArtifact | None:
    for row in rows:
        if getattr(row, "patch_status", None) == "selector_patch_promoted" and getattr(
            row,
            "promotion_status",
            None,
        ) == "approved_for_selector_patch_promotion":
            return row
    return None


def _selector_patch_registry_promotion_summary(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-registry-promotion-summary-v1",
        "patch_artifact_id": getattr(row, "id", None),
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "field_name_hash_prefix": _plain_hash_prefix(str(getattr(row, "field_name_hash_prefix", ""))),
        "selector_hash_prefix": _plain_hash_prefix(str(getattr(row, "selector_hash_prefix", ""))),
        "patch_status": getattr(row, "patch_status", None),
        "promotion_status": getattr(row, "promotion_status", None),
        "application_status": getattr(row, "application_status", None),
        "post_apply_live_trial_status": getattr(row, "post_apply_live_trial_status", None),
        "crawler_field_schema_hash_prefix": _schema_hash_prefix(getattr(crawler, "field_schema_json", None)),
        "registry_metadata_written": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
    }


def _apply_selector_patch_registry_promotion(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object],
) -> None:
    metadata = getattr(crawler, "metadata_json", None)
    metadata_json = dict(metadata) if isinstance(metadata, dict) else {}
    registry_record = {
        **promotion_summary,
        "registry_metadata_written": True,
        "registered_at": datetime.now(UTC).isoformat(),
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
    }
    metadata_json["selector_patch_registry_promotion"] = registry_record
    crawler.metadata_json = metadata_json
    field_schema = getattr(crawler, "field_schema_json", None)
    if isinstance(field_schema, dict):
        updated_schema = dict(field_schema)
        updated_schema["selector_patch_last_promoted"] = {
            "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
            "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
            "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
            "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
            "registered_at": registry_record["registered_at"],
            "raw_selector_returned": False,
        }
        crawler.field_schema_json = updated_schema


def _selector_patch_registry_checkpoint_matches(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object] | None,
) -> bool:
    if not promotion_summary:
        return False
    metadata = getattr(crawler, "metadata_json", None)
    if not isinstance(metadata, dict):
        return False
    checkpoint = metadata.get("selector_patch_registry_promotion")
    if not isinstance(checkpoint, dict):
        return False
    return all(
        checkpoint.get(key) == promotion_summary.get(key)
        for key in (
            "patch_artifact_key_hash_prefix",
            "patch_digest_prefix",
            "field_name_hash_prefix",
            "selector_hash_prefix",
        )
    )


def _script_status_value(status: object) -> str | None:
    if isinstance(status, ScriptStatus):
        return status.value
    if isinstance(status, str):
        return status
    value = getattr(status, "value", None)
    return str(value) if value is not None else None


def _selector_patch_script_registry_activation_summary(
    script: CrawlerScript,
    promotion_summary: dict[str, object],
    *,
    previous_status: str | None,
    activated: bool,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-script-registry-activation-summary-v1",
        "script_id": getattr(script, "id", None),
        "previous_status": previous_status,
        "current_status": _script_status_value(getattr(script, "status", None)),
        "script_path_hash_prefix": _stable_hash_prefix(str(getattr(script, "script_path", ""))),
        "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
        "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
        "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
        "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
        "script_registry_activated": activated,
        "raw_script_path_returned": False,
        "review_note_returned": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
    }


def _apply_selector_patch_script_registry_activation(
    script: CrawlerScript,
    promotion_summary: dict[str, object],
    *,
    previous_status: str | None,
) -> dict[str, object]:
    script.status = ScriptStatus.ACTIVE
    script.is_active = True
    script.reviewed_at = datetime.now(UTC)
    script.review_note = (
        "selector_patch_script_registry_activation:"
        f"{promotion_summary.get('patch_digest_prefix') or 'unknown'}"
    )
    return _selector_patch_script_registry_activation_summary(
        script,
        promotion_summary,
        previous_status=previous_status,
        activated=True,
    )


def _selector_patch_deployment_rollout_summary(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object],
    *,
    previous_deployment_status: str | None,
    deployed: bool,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-deployment-rollout-summary-v1",
        "site_crawler_id": getattr(crawler, "id", None),
        "script_id": getattr(crawler, "script_id", None),
        "previous_deployment_status": previous_deployment_status,
        "current_deployment_status": getattr(crawler, "deployment_status", None),
        "schedule_status": getattr(crawler, "schedule_status", None),
        "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
        "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
        "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
        "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
        "crawler_deployment_status_updated": deployed,
        "schedule_status_changed": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
        "raw_script_path_returned": False,
    }


def _apply_selector_patch_deployment_rollout(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object],
    *,
    previous_deployment_status: str | None,
) -> dict[str, object]:
    deployed_at = datetime.now(UTC).isoformat()
    crawler.deployment_status = "deployed"
    metadata = getattr(crawler, "metadata_json", None)
    metadata_json = dict(metadata) if isinstance(metadata, dict) else {}
    metadata_json["selector_patch_deployment_rollout"] = {
        "profile": "generated-site-crawler-selector-patch-deployment-rollout-checkpoint-v1",
        "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
        "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
        "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
        "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
        "previous_deployment_status": previous_deployment_status,
        "deployment_status": "deployed",
        "deployed_at": deployed_at,
        "schedule_status_changed": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
        "raw_script_path_returned": False,
    }
    crawler.metadata_json = metadata_json
    return _selector_patch_deployment_rollout_summary(
        crawler,
        promotion_summary,
        previous_deployment_status=previous_deployment_status,
        deployed=True,
    )


def _selector_patch_schedule_activation_summary(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object],
    *,
    previous_schedule_status: str | None,
    activated: bool,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-selector-patch-schedule-activation-summary-v1",
        "site_crawler_id": getattr(crawler, "id", None),
        "script_id": getattr(crawler, "script_id", None),
        "deployment_status": getattr(crawler, "deployment_status", None),
        "previous_schedule_status": previous_schedule_status,
        "current_schedule_status": getattr(crawler, "schedule_status", None),
        "next_due_at": getattr(crawler, "next_due_at", None).isoformat()
        if isinstance(getattr(crawler, "next_due_at", None), datetime)
        else None,
        "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
        "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
        "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
        "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
        "crawler_schedule_status_updated": activated,
        "schedule_request_enqueued": False,
        "worker_started": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
        "raw_script_path_returned": False,
    }


def _apply_selector_patch_schedule_activation(
    crawler: GeneratedSiteCrawler,
    promotion_summary: dict[str, object],
    *,
    previous_schedule_status: str | None,
) -> dict[str, object]:
    activated_at = datetime.now(UTC)
    crawler.schedule_status = "active"
    if getattr(crawler, "next_due_at", None) is None:
        crawler.next_due_at = activated_at
    metadata = getattr(crawler, "metadata_json", None)
    metadata_json = dict(metadata) if isinstance(metadata, dict) else {}
    metadata_json["selector_patch_schedule_activation"] = {
        "profile": "generated-site-crawler-selector-patch-schedule-activation-checkpoint-v1",
        "patch_artifact_key_hash_prefix": promotion_summary.get("patch_artifact_key_hash_prefix"),
        "patch_digest_prefix": promotion_summary.get("patch_digest_prefix"),
        "field_name_hash_prefix": promotion_summary.get("field_name_hash_prefix"),
        "selector_hash_prefix": promotion_summary.get("selector_hash_prefix"),
        "previous_schedule_status": previous_schedule_status,
        "schedule_status": "active",
        "activated_at": activated_at.isoformat(),
        "next_due_at": crawler.next_due_at.isoformat() if isinstance(crawler.next_due_at, datetime) else None,
        "schedule_request_enqueued": False,
        "worker_started": False,
        "raw_selector_returned": False,
        "patch_storage_key_returned": False,
        "raw_script_path_returned": False,
    }
    crawler.metadata_json = metadata_json
    return _selector_patch_schedule_activation_summary(
        crawler,
        promotion_summary,
        previous_schedule_status=previous_schedule_status,
        activated=True,
    )


def _selector_patch_schedule_request_enqueue_blockers(
    crawler: GeneratedSiteCrawler,
    *,
    checkpoint_match: bool,
    script_active: bool,
    candidate_summary: dict[str, object] | None,
    now: datetime,
) -> list[str]:
    blockers: list[str] = []
    if candidate_summary is None:
        blockers.append("promoted_selector_patch_required")
    if not checkpoint_match:
        blockers.append("registry_checkpoint_required")
    if not script_active:
        blockers.append("script_registry_activation_required")
    if getattr(crawler, "deployment_status", None) != "deployed":
        blockers.append("deployment_rollout_required")
    if getattr(crawler, "status", None) != "active":
        blockers.append("crawler_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("crawler_review_not_approved")
    if getattr(crawler, "schedule_status", None) != "active":
        blockers.append("schedule_activation_required")
    due_at = getattr(crawler, "next_due_at", None)
    if not isinstance(due_at, datetime):
        blockers.append("next_due_at_missing")
    elif due_at > now:
        blockers.append("next_due_at_not_due")
    blockers.extend(_site_crawler_schedule_blockers(crawler))
    return blockers


def _rollback_selector_patch_application(
    row: GeneratedSiteCrawlerSelectorPatchArtifact,
    crawler: GeneratedSiteCrawler,
    *,
    reviewer_id: str,
    rollback_reason: str | None,
) -> dict[str, object]:
    application_json = getattr(row, "application_json", None)
    application = application_json if isinstance(application_json, dict) else {}
    rollback_private = application.get("rollback_private_json")
    private_snapshot = rollback_private if isinstance(rollback_private, dict) else {}
    previous_schema = private_snapshot.get("previous_field_schema_json")
    current_schema = getattr(crawler, "field_schema_json", None)
    current_schema_hash = _schema_hash_prefix(current_schema)
    expected_updated_hash = _plain_hash_prefix(str(application.get("updated_schema_hash_prefix", "")))
    previous_schema_hash = _plain_hash_prefix(str(private_snapshot.get("previous_schema_hash_prefix", "")))
    findings: list[str] = []
    if getattr(row, "application_status", None) != "applied_selector_patch_to_crawler_schema":
        findings.append("selector_patch_not_applied")
    if not isinstance(previous_schema, dict):
        findings.append("private_previous_schema_snapshot_missing")
    if expected_updated_hash is None:
        findings.append("updated_schema_hash_missing")
    elif current_schema_hash != expected_updated_hash:
        findings.append("current_schema_hash_mismatch")
    restored_schema_hash = _schema_hash_prefix(previous_schema if isinstance(previous_schema, dict) else {})
    if previous_schema_hash is not None and restored_schema_hash != previous_schema_hash:
        findings.append("private_previous_schema_hash_mismatch")
    rollback_status = "rolled_back_selector_patch" if not findings else "blocked_selector_patch_rollback"
    if rollback_status == "rolled_back_selector_patch" and isinstance(previous_schema, dict):
        crawler.field_schema_json = previous_schema
    return {
        "profile": "generated-site-crawler-selector-patch-rollback-v1",
        "patch_artifact_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_artifact_key", ""))),
        "patch_storage_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "patch_storage_key", ""))),
        "patch_digest_prefix": _digest_hash_prefix(str(getattr(row, "patch_digest", ""))),
        "rollback_status": rollback_status,
        "verification_status": getattr(row, "verification_status", None),
        "application_status": getattr(row, "application_status", None),
        "promotion_status": getattr(row, "promotion_status", None),
        "current_schema_hash_prefix": current_schema_hash,
        "expected_updated_schema_hash_prefix": expected_updated_hash,
        "restored_schema_hash_prefix": restored_schema_hash if isinstance(previous_schema, dict) else None,
        "reviewer_id_hash_prefix": _stable_hash_prefix(reviewer_id),
        "rollback_reason_hash_prefix": _stable_hash_prefix(rollback_reason) if rollback_reason else None,
        "crawler_schema_restored": rollback_status == "rolled_back_selector_patch",
        "findings": findings,
        "reviewer_id_returned": False,
        "rollback_reason_returned": False,
        "raw_selector_returned": False,
        "raw_selector_patch_artifact_returned": False,
        "patch_storage_key_returned": False,
        "next_required_step": (
            "rerun_selector_drift_repair_pipeline"
            if rollback_status == "rolled_back_selector_patch"
            else "resolve_selector_patch_rollback_blocker"
        ),
    }


def _selector_patch_health_rollback_candidate_row(
    rows: list[GeneratedSiteCrawlerSelectorPatchArtifact],
) -> GeneratedSiteCrawlerSelectorPatchArtifact | None:
    candidates = [
        row
        for row in rows
        if getattr(row, "patch_status", None)
        in {
            "selector_patch_promoted",
            "selector_patch_applied_to_crawler_schema",
        }
        and getattr(row, "application_status", None) == "applied_selector_patch_to_crawler_schema"
    ]
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda row: (
            getattr(row, "created_at", None) or datetime.min.replace(tzinfo=UTC),
            int(getattr(row, "id", 0) or 0),
        ),
        reverse=True,
    )[0]


def _selector_patch_health_rollback_decision(
    quality_alert: dict[str, object],
    *,
    candidate: GeneratedSiteCrawlerSelectorPatchArtifact | None,
    apply: bool,
) -> dict[str, object]:
    alert_status = str(quality_alert.get("alert_status") or "unknown")
    findings: list[str] = []
    alert_names = [
        _low_cardinality_value(alert.get("alert_name"), fallback="unknown_alert")
        for alert in quality_alert.get("alerts", [])
        if isinstance(alert, dict)
    ]
    if candidate is None:
        findings.append("selector_patch_rollback_candidate_missing")
        return {
            "controller_decision": "no_rollback_candidate",
            "recommended_action": "review_selector_patch_history",
            "rollback_reason": "selector_patch_rollback_candidate_missing",
            "findings": findings,
        }
    if alert_status == "critical" and apply:
        return {
            "controller_decision": "rollback_applied",
            "recommended_action": "rerun_selector_drift_repair_pipeline",
            "rollback_reason": "critical_payload_quality_alert:" + ",".join(alert_names[:5]),
            "findings": ["critical_payload_quality_alert"],
        }
    if alert_status == "critical":
        return {
            "controller_decision": "rollback_recommended",
            "recommended_action": "rerun_with_apply_true_after_operator_review",
            "rollback_reason": "critical_payload_quality_alert:" + ",".join(alert_names[:5]),
            "findings": ["critical_payload_quality_alert", "explicit_apply_required"],
        }
    if alert_status == "warning":
        return {
            "controller_decision": "monitor_or_review",
            "recommended_action": "review_payload_quality_alerts_before_rollback",
            "rollback_reason": "warning_payload_quality_alert:" + ",".join(alert_names[:5]),
            "findings": ["warning_payload_quality_alert"],
        }
    if alert_status == "insufficient_evidence":
        return {
            "controller_decision": "collect_more_evidence",
            "recommended_action": "collect_more_payload_ledger_rows",
            "rollback_reason": "insufficient_payload_quality_evidence",
            "findings": ["insufficient_payload_quality_evidence"],
        }
    return {
        "controller_decision": "no_rollback_needed",
        "recommended_action": "continue_monitoring_promoted_selector_patch",
        "rollback_reason": "payload_quality_alert_status_ok",
        "findings": [],
    }


def _schema_hash_prefix(value: object) -> str:
    encoded = json.dumps(value if isinstance(value, dict) else {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def _serialize_selector_drift_repair_process_request(
    row: GeneratedCrawlerAutomationRequest,
) -> dict[str, object]:
    return {
        "request_id": getattr(row, "id", None),
        "script_id": getattr(row, "script_id", None),
        "latest_run_id": getattr(row, "latest_run_id", None),
        "automation_kind": getattr(row, "automation_kind", None),
        "automation_status": getattr(row, "automation_status", None),
        "deployment_status": getattr(row, "deployment_status", None),
        "trigger": getattr(row, "trigger", None),
        "request_status": getattr(row, "request_status", None),
        "claim_token_hash_prefix": getattr(row, "claim_token_hash_prefix", None),
        "claim_count": getattr(row, "claim_count", None),
        "completed_at": (
            _normalize_datetime(getattr(row, "completed_at")).isoformat()
            if isinstance(getattr(row, "completed_at", None), datetime)
            else None
        ),
        "completion_status": getattr(row, "completion_status", None),
        "run_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "run_key", ""))),
        "run_key_returned": False,
        "request_json_returned": False,
    }


def _selector_drift_findings(
    *,
    quality_trend: dict[str, object],
    field_profiles: list[dict[str, object]],
    crawler_missing: bool,
    expected_field_count: int,
) -> list[str]:
    findings: list[str] = []
    if crawler_missing:
        findings.append("site_crawler_not_found")
    if expected_field_count <= 0:
        findings.append("field_schema_missing")
    if _int_profile_value(quality_trend.get("selector_missing_count")):
        findings.append("selector_version_missing")
    if _int_profile_value(quality_trend.get("selector_mismatch_count")):
        findings.append("selector_version_mismatch")
    if _int_profile_value(quality_trend.get("schema_mismatch_count")):
        findings.append("schema_version_mismatch")
    if _int_profile_value(quality_trend.get("rejected_payload_count")):
        findings.append("rejected_payloads_observed")
    if _int_profile_value(quality_trend.get("template_noise_over_policy_count")):
        findings.append("template_noise_over_policy_observed")
    if _int_profile_value(quality_trend.get("payloads_with_field_evidence_count")) <= 0 and expected_field_count > 0:
        findings.append("field_evidence_missing")
    if any(field.get("repair_candidate") is True for field in field_profiles):
        findings.append("field_missing_rate_repair_candidates")
    return findings


def _bucket_counts(bucket: dict[str, object], key: str) -> dict[str, int]:
    value = bucket.get(key)
    if not isinstance(value, dict):
        value = {}
        bucket[key] = value
    return value


def _increment_bucket_int(bucket: dict[str, object], key: str) -> None:
    value = bucket.get(key, 0)
    bucket[key] = (value if isinstance(value, int) and not isinstance(value, bool) else 0) + 1


def _ratio_or_zero(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _int_profile_value(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _float_profile_value(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _payload_quality_run_key(value: object) -> str:
    run_id = _optional_int_or_none(value)
    return f"run-{run_id}" if run_id is not None else "run-missing"


def _payload_quality_day_key(value: object) -> str:
    if isinstance(value, datetime):
        return _normalize_datetime(value).date().isoformat()
    return "day-missing"


def _expected_template_noise_ratio(crawler: GeneratedSiteCrawler | None) -> float | None:
    if crawler is None:
        return None
    quality_slo = getattr(crawler, "quality_slo_json", None)
    if isinstance(quality_slo, dict):
        ratio = _optional_row_ratio(quality_slo.get("max_template_noise_ratio"))
        if ratio is not None:
            return ratio
    storage_policy = getattr(crawler, "storage_policy_json", None)
    if isinstance(storage_policy, dict):
        return _optional_row_ratio(storage_policy.get("max_template_noise_ratio"))
    return None


def _expected_schema_version(crawler: GeneratedSiteCrawler | None) -> str | None:
    return _field_schema_version_value(
        getattr(crawler, "field_schema_json", None) if crawler is not None else None,
        keys=("schema_version", "extraction_schema_version", "version"),
    )


def _expected_selector_version(crawler: GeneratedSiteCrawler | None) -> str | None:
    field_schema = getattr(crawler, "field_schema_json", None) if crawler is not None else None
    direct = _field_schema_version_value(
        field_schema,
        keys=("selector_version", "selectors_version", "extraction_selector_version"),
    )
    if direct is not None:
        return direct
    selectors = field_schema.get("selectors") if isinstance(field_schema, dict) else None
    return _field_schema_version_value(
        selectors,
        keys=("selector_version", "selectors_version", "version"),
    )


def _field_schema_version_value(value: object, *, keys: tuple[str, ...]) -> str | None:
    if not isinstance(value, dict):
        return None
    for key in keys:
        item = value.get(key)
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and len(text) <= 64:
            return text
    return None


def _version_value(value: object) -> str:
    if value in (None, ""):
        return "missing"
    return _low_cardinality_value(value, fallback="invalid")


def _version_compatibility_status(*, observed: str, expected: str | None) -> str:
    if observed == "missing":
        return "missing"
    if observed == "invalid":
        return "invalid"
    if expected is None:
        return "observed_without_expected_version"
    if observed == expected:
        return "compatible"
    return "mismatch"


def _storage_contract_summary(policy: dict[str, Any]) -> dict[str, object]:
    return {
        "profile": SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE,
        "single_primary_payload": policy["single_primary_payload"],
        "primary_payload_pointer_field": policy["primary_payload_pointer_field"],
        "db_inline_primary_payload_allowed": policy["db_inline_primary_payload_allowed"],
        "payload_kind": policy["payload_kind"],
        "compression": policy.get("compression"),
        "max_payload_bytes": policy["max_payload_bytes"],
        "max_template_noise_ratio": policy["max_template_noise_ratio"],
        "storage_skip_decision_enabled": policy.get("storage_skip_decision_enabled", False),
        "near_duplicate_skip_enabled": policy.get("near_duplicate_skip_enabled", False),
        "cross_crawler_exact_signature_skip_enabled": policy.get(
            "cross_crawler_exact_signature_skip_enabled",
            False,
        ),
        "minhash_lsh_index_enabled": policy.get("minhash_lsh_index_enabled", False),
        "minhash_permutation_count": policy.get("minhash_permutation_count"),
        "lsh_band_count": policy.get("lsh_band_count"),
        "similarity_storage_skip_enabled": policy.get("similarity_storage_skip_enabled", False),
        "cross_crawler_similarity_storage_skip_enabled": policy.get(
            "cross_crawler_similarity_storage_skip_enabled",
            False,
        ),
        "similarity_storage_skip_min_score": policy.get("similarity_storage_skip_min_score"),
        "similarity_storage_skip_candidate_limit": policy.get("similarity_storage_skip_candidate_limit"),
        "field_similarity_storage_skip_enabled": policy.get("field_similarity_storage_skip_enabled", False),
        "cross_crawler_field_similarity_storage_skip_enabled": policy.get(
            "cross_crawler_field_similarity_storage_skip_enabled",
            False,
        ),
        "field_similarity_storage_skip_min_shared_fields": policy.get(
            "field_similarity_storage_skip_min_shared_fields"
        ),
        "field_similarity_storage_skip_candidate_limit": policy.get("field_similarity_storage_skip_candidate_limit"),
        "schema_selector_enforcement_enabled": policy.get("schema_selector_enforcement_enabled", False),
        "enforce_schema_version": policy.get("enforce_schema_version", False),
        "enforce_selector_version": policy.get("enforce_selector_version", False),
    }


def _serialize_site_crawler_schedule_request(
    *,
    crawler: GeneratedSiteCrawler,
    request: GeneratedCrawlerAutomationRequest | None,
    request_status: str,
    blockers: list[str],
) -> dict[str, object]:
    return {
        "crawler_id": _required_positive_int(getattr(crawler, "id", None), field_name="crawler_id"),
        "crawler_key": getattr(crawler, "crawler_key", None),
        "script_id": _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id"),
        "latest_run_id": _optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id"),
        "request_id": getattr(request, "id", None) if request is not None else None,
        "run_key": _site_crawler_schedule_run_key(crawler),
        "request_status": request_status,
        "automation_kind": "schedule",
        "automation_status": "site_crawler_schedule_due",
        "deployment_status": getattr(crawler, "deployment_status", None),
        "next_due_at": _datetime_iso(getattr(crawler, "next_due_at", None)),
        "blockers": blockers,
    }


def _site_crawler_schedule_request_json(
    *,
    crawler: GeneratedSiteCrawler,
    run_key: str,
    requested_at: datetime,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-schedule-request-v1",
        "source": "generated_site_crawlers",
        "crawler": {
            "id": getattr(crawler, "id", None),
            "crawler_key": getattr(crawler, "crawler_key", None),
            "site_name": getattr(crawler, "site_name", None),
            "script_id": getattr(crawler, "script_id", None),
            "latest_run_id": getattr(crawler, "latest_run_id", None),
            "route_package_id": getattr(crawler, "route_package_id", None),
            "status": getattr(crawler, "status", None),
            "deployment_status": getattr(crawler, "deployment_status", None),
            "schedule_status": getattr(crawler, "schedule_status", None),
            "review_status": getattr(crawler, "review_status", None),
            "next_due_at": _datetime_iso(getattr(crawler, "next_due_at", None)),
        },
        "run_key": run_key,
        "requested_at": requested_at.isoformat(),
        "schedule": _compact_schedule(getattr(crawler, "schedule_json", None)),
        "scope": _compact_scope(getattr(crawler, "scope_json", None)),
        "topic_objective": _compact_topic_objective(getattr(crawler, "topic_objective_json", None)),
        "seed_url_count": _list_count(getattr(crawler, "seed_urls_json", None)),
        "storage_contract": _storage_contract_summary(getattr(crawler, "storage_policy_json", {})),
        "execution_policy": {
            "launch_crawler": False,
            "requires_manual_or_future_worker": True,
            "advances_next_due_at": False,
        },
        "limitations": [
            "request_metadata_only",
            "not_schedule_daemon",
            "not_crawler_execution",
            "not_cursor_advancement",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _site_crawler_schedule_run_key(crawler: GeneratedSiteCrawler) -> str:
    crawler_id = _required_positive_int(getattr(crawler, "id", None), field_name="crawler_id")
    script_id = _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id")
    latest_run_id = _optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id")
    due_at = getattr(crawler, "next_due_at", None)
    due_part = _run_key_datetime_part(due_at)
    run_id_part = f"run-{latest_run_id}" if latest_run_id is not None else "run-none"
    return f"generated-site-crawler:schedule:crawler-{crawler_id}:script-{script_id}:{run_id_part}:due-{due_part}"


def _site_crawler_schedule_blockers(crawler: GeneratedSiteCrawler) -> list[str]:
    blockers: list[str] = []
    if getattr(crawler, "latest_run_id", None) is None:
        blockers.append("missing_latest_generated_run")
    storage_policy = getattr(crawler, "storage_policy_json", None)
    if not _has_complete_single_payload_storage_contract(storage_policy):
        blockers.append("missing_single_payload_storage_contract")
    return blockers


def _schedule_cursor_advancement_response(
    *,
    crawler: GeneratedSiteCrawler | None,
    request: GeneratedCrawlerAutomationRequest,
    advancement_status: str,
    advanced_at: datetime,
    completion_status: str | None,
    previous_next_due_at: datetime | None,
    next_due_at: datetime | None,
    blockers: list[str],
    cursor_policy: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCEMENT_PROFILE,
        "source": "generated_site_crawlers_and_generated_crawler_automation_requests",
        "request_id": getattr(request, "id", None),
        "run_key": getattr(request, "run_key", None),
        "automation_kind": getattr(request, "automation_kind", None),
        "request_status": getattr(request, "request_status", None),
        "completion_status": completion_status,
        "advancement_status": advancement_status,
        "advanced_at": advanced_at.isoformat(),
        "site_crawler_id": getattr(crawler, "id", None) if crawler is not None else _schedule_request_crawler_id(request),
        "crawler_key": getattr(crawler, "crawler_key", None) if crawler is not None else None,
        "script_id": getattr(crawler, "script_id", None) if crawler is not None else getattr(request, "script_id", None),
        "latest_run_id": getattr(crawler, "latest_run_id", None) if crawler is not None else getattr(request, "latest_run_id", None),
        "previous_next_due_at": _datetime_iso(previous_next_due_at),
        "next_due_at": _datetime_iso(next_due_at),
        "last_scheduled_at": _datetime_iso(getattr(crawler, "last_scheduled_at", None)) if crawler is not None else None,
        "last_success_at": _datetime_iso(getattr(crawler, "last_success_at", None)) if crawler is not None else None,
        "last_failure_at": _datetime_iso(getattr(crawler, "last_failure_at", None)) if crawler is not None else None,
        "cursor_policy": cursor_policy,
        "blockers": blockers,
        "limitations": [
            "cursor_advancement_gate_only",
            "terminal_schedule_request_required",
            "due_window_match_required",
            "not_schedule_daemon",
            "not_crawler_execution",
            "not_worker_claim",
            "not_auto_script_promotion",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _schedule_worker_tick_response(
    *,
    request: GeneratedCrawlerAutomationRequest | None,
    crawler: GeneratedSiteCrawler | None,
    run: GeneratedScriptRun | None,
    tick_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claimed_at: datetime,
    claim_expires_at: datetime,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    blockers: list[str],
    skipped_request_profiles: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_PROFILE,
        "source": "generated_crawler_automation_requests_and_generated_site_crawlers",
        "tick_result": tick_result,
        "plan_status": "blocked" if blockers else ("ready" if request is not None else "idle"),
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "request": _schedule_worker_request_summary(request) if request is not None else None,
        "execution_plan": (
            _schedule_worker_execution_plan(
                request=request,
                crawler=crawler,
                run=run,
                blockers=blockers,
            )
            if request is not None
            else None
        ),
        "blockers": blockers,
        "skipped_request_count": len(skipped_request_profiles),
        "skipped_request_profiles": skipped_request_profiles,
        "execution_policy": {
            "claim_request": request is not None,
            "launch_crawler": False,
            "completes_request": False,
            "advances_cursor": False,
            "writes_payload": False,
            "claim_token_returned_once": request is not None,
        },
        "operator_next_steps": (
            [
                "use_claim_token_with_existing_automation_completion_endpoint_after_external_worker_finishes",
                "write_useful_payloads_with_site_crawler_payload_writer_endpoint",
                "advance_schedule_cursor_only_after_terminal_completion",
            ]
            if request is not None and not blockers
            else []
        ),
        "limitations": [
            "worker_tick_claim_and_plan_only",
            "bounded_pending_schedule_scan",
            "not_schedule_daemon_loop",
            "not_crawler_execution",
            "not_payload_writer",
            "not_completion_protocol",
            "not_cursor_advancement",
            "not_auto_script_promotion",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _schedule_worker_request_summary(request: GeneratedCrawlerAutomationRequest) -> dict[str, object]:
    return {
        "id": getattr(request, "id", None),
        "run_key": getattr(request, "run_key", None),
        "script_id": getattr(request, "script_id", None),
        "latest_run_id": getattr(request, "latest_run_id", None),
        "automation_kind": getattr(request, "automation_kind", None),
        "automation_status": getattr(request, "automation_status", None),
        "request_status": getattr(request, "request_status", None),
        "requested_at": _datetime_iso(getattr(request, "requested_at", None)),
        "claimed_by_worker": getattr(request, "claimed_by_worker", None),
        "claimed_at": _datetime_iso(getattr(request, "claimed_at", None)),
        "claim_expires_at": _datetime_iso(getattr(request, "claim_expires_at", None)),
        "claim_count": _non_negative_int(getattr(request, "claim_count", None)),
    }


def _schedule_worker_execution_plan(
    *,
    request: GeneratedCrawlerAutomationRequest,
    crawler: GeneratedSiteCrawler | None,
    run: GeneratedScriptRun | None,
    blockers: list[str],
) -> dict[str, object]:
    request_json = getattr(request, "request_json", None)
    schedule = request_json.get("schedule") if isinstance(request_json, dict) else None
    scope = request_json.get("scope") if isinstance(request_json, dict) else None
    topic_objective = request_json.get("topic_objective") if isinstance(request_json, dict) else None
    seed_url_count = _optional_non_negative_row_int(request_json.get("seed_url_count")) if isinstance(request_json, dict) else None
    storage_contract = (
        _safe_storage_contract_summary(getattr(crawler, "storage_policy_json", None))
        if crawler is not None
        else _safe_storage_contract_summary(request_json.get("storage_contract") if isinstance(request_json, dict) else None)
    )
    due_at = _schedule_request_due_at(request)
    script_id = getattr(crawler, "script_id", None) if crawler is not None else getattr(request, "script_id", None)
    latest_run_id = (
        getattr(crawler, "latest_run_id", None)
        if crawler is not None
        else getattr(request, "latest_run_id", None)
    )
    return {
        "profile": "generated-site-crawler-schedule-execution-plan-v1",
        "plan_status": "blocked" if blockers else "ready",
        "request_id": getattr(request, "id", None),
        "run_key": getattr(request, "run_key", None),
        "site_crawler_id": getattr(crawler, "id", None) if crawler is not None else _schedule_request_crawler_id(request),
        "crawler_key": getattr(crawler, "crawler_key", None) if crawler is not None else None,
        "script_id": script_id,
        "latest_run_id": latest_run_id,
        "generated_run_status": getattr(run, "status", None) if run is not None else None,
        "route_package_id": getattr(crawler, "route_package_id", None) if crawler is not None else None,
        "due_window": {
            "request_due_at": _datetime_iso(due_at),
            "crawler_next_due_at": _datetime_iso(getattr(crawler, "next_due_at", None)) if crawler is not None else None,
        },
        "schedule": schedule if isinstance(schedule, dict) else _compact_schedule(getattr(crawler, "schedule_json", None)),
        "scope": scope if isinstance(scope, dict) else _compact_scope(getattr(crawler, "scope_json", None)),
        "topic_objective": (
            topic_objective
            if isinstance(topic_objective, dict)
            else _compact_topic_objective(getattr(crawler, "topic_objective_json", None))
        ),
        "seed_url_count": seed_url_count if seed_url_count is not None else _list_count(getattr(crawler, "seed_urls_json", None)),
        "storage_contract": storage_contract,
        "expected_outputs": {
            "useful_payload_writer_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/payloads",
            "completion_endpoint": "/api/generated-scripts/automation-requests/{request_id}/complete",
            "cursor_advancement_endpoint": (
                "/api/generated-scripts/site-crawlers/schedule-requests/{request_id}/advance-cursor"
            ),
            "payload_kind": storage_contract.get("payload_kind"),
            "single_primary_payload": storage_contract.get("single_primary_payload") is True,
        },
        "policy_flags": {
            "launch_crawler": False,
            "completes_request": False,
            "advances_cursor": False,
            "writes_payload": False,
            "raw_seed_urls_returned": False,
            "raw_script_source_returned": False,
        },
        "blockers": blockers,
    }


def _schedule_worker_skipped_request_profile(request: GeneratedCrawlerAutomationRequest) -> dict[str, object]:
    return {
        "request_id": getattr(request, "id", None),
        "run_key": getattr(request, "run_key", None),
        "automation_kind": getattr(request, "automation_kind", None),
        "automation_status": getattr(request, "automation_status", None),
        "request_status": getattr(request, "request_status", None),
        "skip_reason": "not_site_crawler_schedule_due",
    }


def _frontier_attempt_capture_key(attempt: FrontierAttempt) -> tuple[str | None, int | None]:
    result = getattr(attempt, "result_json", None)
    if not isinstance(result, dict):
        return None, None
    capture_kind = result.get("capture_kind")
    capture_id = result.get("capture_id")
    if not isinstance(capture_kind, str) or not capture_kind.strip():
        return None, None
    try:
        parsed_capture_id = int(capture_id)
    except (TypeError, ValueError):
        return None, None
    if parsed_capture_id < 1:
        return None, None
    return capture_kind.strip(), parsed_capture_id


def _site_crawler_schedule_worker_blockers(
    *,
    request: GeneratedCrawlerAutomationRequest,
    crawler: GeneratedSiteCrawler | None,
    run: GeneratedScriptRun | None,
) -> list[str]:
    blockers: list[str] = []
    if getattr(request, "automation_kind", None) != "schedule":
        blockers.append("request_not_schedule_kind")
    if getattr(request, "automation_status", None) != "site_crawler_schedule_due":
        blockers.append("request_not_site_crawler_schedule_due")
    if getattr(request, "request_status", None) != "pending":
        blockers.append("request_not_pending")
    request_crawler_id = _schedule_request_crawler_id(request)
    if request_crawler_id is None:
        blockers.append("missing_site_crawler_id")
    if crawler is None:
        blockers.append("site_crawler_not_found")
        return blockers
    if getattr(crawler, "status", None) != "active":
        blockers.append("site_crawler_not_active")
    if getattr(crawler, "schedule_status", None) != "active":
        blockers.append("site_crawler_schedule_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("site_crawler_not_approved")
    if not _has_complete_single_payload_storage_contract(getattr(crawler, "storage_policy_json", None)):
        blockers.append("missing_single_payload_storage_contract")
    request_script_id = _optional_int_or_none(getattr(request, "script_id", None))
    crawler_script_id = _optional_int_or_none(getattr(crawler, "script_id", None))
    if request_script_id != crawler_script_id:
        blockers.append("request_script_mismatch")
    request_latest_run_id = _optional_int_or_none(getattr(request, "latest_run_id", None))
    crawler_latest_run_id = _optional_int_or_none(getattr(crawler, "latest_run_id", None))
    if crawler_latest_run_id is None:
        blockers.append("missing_latest_generated_run")
    elif request_latest_run_id is not None and request_latest_run_id != crawler_latest_run_id:
        blockers.append("request_latest_run_mismatch")
    if run is not None and _optional_int_or_none(getattr(run, "script_id", None)) != crawler_script_id:
        blockers.append("latest_generated_run_script_mismatch")
    request_due_at = _schedule_request_due_at(request)
    if request_due_at is None:
        blockers.append("missing_request_due_window")
    elif not _datetime_equal(getattr(crawler, "next_due_at", None), request_due_at):
        blockers.append("crawler_due_window_changed")
    if _schedule_interval_hours(getattr(crawler, "schedule_json", None)) is None:
        blockers.append("unsupported_schedule_interval")
    return blockers


def _safe_storage_contract_summary(value: object) -> dict[str, object]:
    if _has_complete_single_payload_storage_contract(value):
        assert isinstance(value, dict)
        return _storage_contract_summary(value)
    return {
        "profile": SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE,
        "contract_complete": False,
        "single_primary_payload": value.get("single_primary_payload") if isinstance(value, dict) else None,
        "primary_payload_pointer_field": value.get("primary_payload_pointer_field") if isinstance(value, dict) else None,
        "db_inline_primary_payload_allowed": (
            value.get("db_inline_primary_payload_allowed") if isinstance(value, dict) else None
        ),
        "payload_kind": value.get("payload_kind") if isinstance(value, dict) else None,
    }


def _schedule_request_crawler_id(request: GeneratedCrawlerAutomationRequest) -> int | None:
    request_json = getattr(request, "request_json", None)
    if not isinstance(request_json, dict):
        return None
    crawler = request_json.get("crawler")
    if not isinstance(crawler, dict):
        return None
    try:
        return _optional_positive_int(crawler.get("id"), field_name="request_json.crawler.id")
    except ValueError:
        return None


def _schedule_request_due_at(request: GeneratedCrawlerAutomationRequest) -> datetime | None:
    request_json = getattr(request, "request_json", None)
    if not isinstance(request_json, dict):
        return None
    crawler = request_json.get("crawler")
    if isinstance(crawler, dict):
        parsed = _parse_iso_datetime(crawler.get("next_due_at"))
        if parsed is not None:
            return parsed
    return _parse_iso_datetime(request_json.get("next_due_at"))


def _schedule_request_completion_status(request: GeneratedCrawlerAutomationRequest) -> str | None:
    completion_status = getattr(request, "completion_status", None)
    if completion_status in {"completed", "failed"}:
        return completion_status
    return None


def _schedule_cursor_advancement_metadata(request: GeneratedCrawlerAutomationRequest) -> dict[str, object] | None:
    completion_json = getattr(request, "completion_json", None)
    if not isinstance(completion_json, dict):
        return None
    advancement = completion_json.get("schedule_cursor_advancement")
    if not isinstance(advancement, dict):
        return None
    if advancement.get("profile") != GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCEMENT_PROFILE:
        return None
    return advancement


def _schedule_cursor_advancement_blockers(
    *,
    crawler: GeneratedSiteCrawler,
    request: GeneratedCrawlerAutomationRequest,
    completion_status: str | None,
    previous_next_due_at: datetime | None,
) -> list[str]:
    blockers: list[str] = []
    if getattr(request, "automation_kind", None) != "schedule":
        blockers.append("request_not_schedule_kind")
    request_status = getattr(request, "request_status", None)
    if request_status not in {"completed", "failed"}:
        blockers.append("request_not_terminal")
    if completion_status not in {"completed", "failed"}:
        blockers.append("missing_completion_status")
    elif request_status in {"completed", "failed"} and completion_status != request_status:
        blockers.append("request_completion_status_mismatch")
    if previous_next_due_at is None:
        blockers.append("missing_request_due_window")
    if getattr(crawler, "status", None) != "active":
        blockers.append("site_crawler_not_active")
    if getattr(crawler, "schedule_status", None) != "active":
        blockers.append("site_crawler_schedule_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("site_crawler_not_approved")
    if _optional_int_or_none(getattr(request, "script_id", None)) != _optional_int_or_none(
        getattr(crawler, "script_id", None)
    ):
        blockers.append("request_script_mismatch")
    request_latest_run_id = _optional_int_or_none(getattr(request, "latest_run_id", None))
    crawler_latest_run_id = _optional_int_or_none(getattr(crawler, "latest_run_id", None))
    if request_latest_run_id is not None and request_latest_run_id != crawler_latest_run_id:
        blockers.append("request_latest_run_mismatch")
    current_next_due_at = getattr(crawler, "next_due_at", None)
    if previous_next_due_at is not None and not _datetime_equal(current_next_due_at, previous_next_due_at):
        blockers.append("crawler_due_window_changed")
    if _schedule_interval_hours(getattr(crawler, "schedule_json", None)) is None:
        blockers.append("unsupported_schedule_interval")
    return blockers


def _next_due_at_for_schedule(
    *,
    schedule: object,
    previous_due_at: datetime,
    completed_at: datetime,
    cursor_watermark_at: datetime,
    completion_status: str,
) -> datetime:
    interval_hours = _schedule_interval_hours(schedule)
    if interval_hours is None:
        raise ValueError("schedule.interval_hours is required for cursor advancement")
    if completion_status == "failed":
        retry_minutes = _schedule_failure_retry_minutes(schedule)
        if retry_minutes is not None:
            return max(completed_at + timedelta(minutes=retry_minutes), cursor_watermark_at)
    interval = timedelta(hours=interval_hours)
    next_due_at = previous_due_at + interval
    if _schedule_missed_run_policy(schedule) == "skip_missed_windows":
        step_count = 0
        while next_due_at <= cursor_watermark_at and step_count < 10_000:
            next_due_at += interval
            step_count += 1
    return next_due_at


def _schedule_cursor_policy(schedule: object, completion_status: object) -> dict[str, object]:
    interval_hours = _schedule_interval_hours(schedule)
    failure_retry_minutes = _schedule_failure_retry_minutes(schedule)
    return {
        "profile": "generated-site-crawler-interval-schedule-cursor-policy-v1",
        "schedule_model": "interval_hours",
        "interval_hours": interval_hours,
        "failure_retry_minutes": failure_retry_minutes,
        "completion_status": completion_status,
        "missed_run_policy": _schedule_missed_run_policy(schedule),
        "advances_next_due_at": True,
        "requires_terminal_request": True,
        "requires_due_window_match": True,
        "launches_crawler": False,
    }


def _completion_json_with_schedule_cursor_advancement(
    *,
    request: GeneratedCrawlerAutomationRequest,
    crawler: GeneratedSiteCrawler,
    previous_next_due_at: datetime,
    next_due_at: datetime,
    advanced_at: datetime,
    completed_at: datetime,
    completion_status: str,
) -> dict[str, object]:
    completion_json = getattr(request, "completion_json", None)
    result = dict(completion_json) if isinstance(completion_json, dict) else {}
    result["schedule_cursor_advancement"] = {
        "profile": GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCEMENT_PROFILE,
        "advanced_at": advanced_at.isoformat(),
        "completed_at": completed_at.isoformat(),
        "completion_status": completion_status,
        "site_crawler_id": getattr(crawler, "id", None),
        "request_id": getattr(request, "id", None),
        "run_key": getattr(request, "run_key", None),
        "previous_next_due_at": previous_next_due_at.isoformat(),
        "next_due_at": next_due_at.isoformat(),
        "cursor_policy": _schedule_cursor_policy(getattr(crawler, "schedule_json", None), completion_status),
        "execution_policy": {
            "launch_crawler": False,
            "advances_next_due_at": True,
        },
    }
    return result


def _schedule_interval_hours(schedule: object) -> int | None:
    if not isinstance(schedule, dict):
        return None
    value = schedule.get("interval_hours")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _schedule_failure_retry_minutes(schedule: object) -> int | None:
    if not isinstance(schedule, dict):
        return None
    value = schedule.get("failure_retry_minutes")
    if value is None:
        value = schedule.get("failure_retry_after_minutes")
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _schedule_missed_run_policy(schedule: object) -> str:
    if not isinstance(schedule, dict):
        return "skip_missed_windows"
    value = schedule.get("missed_run_policy")
    if value == "preserve_backlog_one_interval":
        return "preserve_backlog_one_interval"
    return "skip_missed_windows"


def _normalize_datetime(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("datetime value is required")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_iso_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return _normalize_datetime(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _normalize_datetime(parsed)


def _datetime_equal(left: object, right: object) -> bool:
    if not isinstance(left, datetime) or not isinstance(right, datetime):
        return False
    return _normalize_datetime(left) == _normalize_datetime(right)


def _optional_int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _has_complete_single_payload_storage_contract(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("profile") != SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE:
        return False
    if value.get("single_primary_payload") is not True:
        return False
    if value.get("primary_payload_pointer_field") != "payload_storage_key":
        return False
    if value.get("db_inline_primary_payload_allowed") is not False:
        return False
    if value.get("payload_kind") not in ALLOWED_PAYLOAD_KINDS:
        return False
    required_keys = {
        "max_payload_bytes",
        "max_template_noise_ratio",
    }
    return required_keys.issubset(value)


def _validated_useful_payload_storage_policy(value: object) -> dict[str, object]:
    if not _has_complete_single_payload_storage_contract(value):
        raise ValueError("missing_single_payload_storage_contract")
    assert isinstance(value, dict)
    policy = dict(value)
    payload_kind = str(policy["payload_kind"])
    if payload_kind not in GENERATED_USEFUL_PAYLOAD_KINDS:
        raise ValueError("storage_policy.payload_kind must be a generated useful payload kind")
    backend = _required_text(
        policy.get("payload_storage_backend", "artifact_storage"),
        field_name="storage_policy.payload_storage_backend",
        max_length=64,
    )
    if backend != "artifact_storage":
        raise ValueError("storage_policy.payload_storage_backend must be artifact_storage")
    hash_algorithm = _required_text(
        policy.get("payload_hash_algorithm", "sha256"),
        field_name="storage_policy.payload_hash_algorithm",
        max_length=32,
    )
    if hash_algorithm != "sha256":
        raise ValueError("storage_policy.payload_hash_algorithm must be sha256")
    policy["payload_storage_backend"] = backend
    policy["payload_hash_algorithm"] = hash_algorithm
    policy["max_payload_bytes"] = _required_positive_int(
        policy.get("max_payload_bytes"),
        field_name="storage_policy.max_payload_bytes",
    )
    policy["max_template_noise_ratio"] = _ratio(
        policy.get("max_template_noise_ratio"),
        field_name="storage_policy.max_template_noise_ratio",
    )
    policy["near_duplicate_skip_enabled"] = bool(policy.get("near_duplicate_skip_enabled", False))
    policy["cross_crawler_exact_signature_skip_enabled"] = bool(
        policy.get("cross_crawler_exact_signature_skip_enabled", False)
    )
    _normalize_minhash_lsh_storage_policy(policy)
    _normalize_similarity_storage_skip_policy(policy)
    _normalize_schema_selector_enforcement_policy(policy)
    return policy


def _useful_payload_write_blockers(
    crawler: GeneratedSiteCrawler,
    *,
    run_id: int,
) -> list[str]:
    blockers: list[str] = []
    if getattr(crawler, "status", None) != "active":
        blockers.append("site_crawler_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("site_crawler_not_approved")
    latest_run_id = _optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id")
    if latest_run_id is None:
        blockers.append("missing_latest_generated_run")
    elif latest_run_id != run_id:
        blockers.append("generated_run_is_not_latest_for_site_crawler")
    crawler_script_id = _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id")
    _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id")
    return blockers


def _payload_content_signature(*, payload_bytes: bytes, content_type: str) -> str:
    normalized = _normalized_payload_for_signature(payload_bytes, content_type=content_type)
    return f"sha256:{hashlib.sha256(normalized).hexdigest()}"


def _existing_stored_primary_payload_for_source_capture(
    db: Session,
    *,
    site_crawler_id: int,
    source_capture_kind: str,
    source_capture_id: int,
) -> GeneratedSiteCrawlerPayload | None:
    return (
        db.query(GeneratedSiteCrawlerPayload)
        .filter(GeneratedSiteCrawlerPayload.site_crawler_id == site_crawler_id)
        .filter(GeneratedSiteCrawlerPayload.source_capture_kind == source_capture_kind)
        .filter(GeneratedSiteCrawlerPayload.source_capture_id == source_capture_id)
        .filter(GeneratedSiteCrawlerPayload.payload_role == "primary")
        .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
        .one_or_none()
    )


def _normalized_payload_for_signature(payload_bytes: bytes, *, content_type: str) -> bytes:
    content_type_lower = content_type.lower()
    if "json" in content_type_lower:
        try:
            parsed = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return payload_bytes
        return json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if content_type_lower.startswith("text/") or "charset=utf-8" in content_type_lower:
        try:
            text = payload_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return payload_bytes
        return " ".join(text.split()).encode("utf-8")
    return payload_bytes


def _record_payload_lsh_bands(
    db: Session,
    *,
    row: GeneratedSiteCrawlerPayload,
    payload_bytes: bytes,
    content_type: str,
    storage_policy: dict[str, object],
) -> int:
    payload_id = _required_positive_int(getattr(row, "id", None), field_name="payload_id")
    site_crawler_id = _required_positive_int(getattr(row, "site_crawler_id", None), field_name="site_crawler_id")
    generated_run_id = _required_positive_int(getattr(row, "generated_run_id", None), field_name="generated_run_id")
    content_signature = _required_text(
        getattr(row, "content_signature", None),
        field_name="content_signature",
        max_length=71,
    )
    permutation_count = _required_positive_int(
        storage_policy.get("minhash_permutation_count", DEFAULT_MINHASH_PERMUTATION_COUNT),
        field_name="storage_policy.minhash_permutation_count",
    )
    band_count = _required_positive_int(
        storage_policy.get("lsh_band_count", DEFAULT_LSH_BAND_COUNT),
        field_name="storage_policy.lsh_band_count",
    )
    minhash = _payload_minhash_signature(
        payload_bytes=payload_bytes,
        content_type=content_type,
        permutation_count=permutation_count,
    )
    signature_values = minhash["signature"]
    signature_digest_prefix = hashlib.sha256(
        ",".join(str(value) for value in signature_values).encode("ascii")
    ).hexdigest()[:16]
    band_size = permutation_count // band_count
    written_count = 0
    for band_index in range(band_count):
        start = band_index * band_size
        band_values = signature_values[start : start + band_size]
        band_hash = hashlib.sha256(
            f"{band_index}:".encode("ascii")
            + ",".join(str(value) for value in band_values).encode("ascii")
        ).hexdigest()
        db.add(
            GeneratedSiteCrawlerPayloadLshBand(
                payload_id=payload_id,
                site_crawler_id=site_crawler_id,
                generated_run_id=generated_run_id,
                content_signature=content_signature,
                band_index=band_index,
                band_hash=band_hash,
                shingle_count=int(minhash["shingle_count"]),
                minhash_permutation_count=permutation_count,
                lsh_band_count=band_count,
                signature_digest_prefix=signature_digest_prefix,
                band_json={
                    "profile": "generated-site-crawler-payload-minhash-lsh-band-v1",
                    "algorithm": MINHASH_LSH_ALGORITHM,
                    "band_index": band_index,
                    "band_size": band_size,
                    "band_hash_prefix": band_hash[:16],
                    "signature_digest_prefix": signature_digest_prefix,
                    "shingle_count": int(minhash["shingle_count"]),
                    "raw_payload_stored": False,
                    "raw_text_stored": False,
                },
            )
        )
        written_count += 1
    return written_count


def _payload_minhash_signature(
    *,
    payload_bytes: bytes,
    content_type: str,
    permutation_count: int,
) -> dict[str, object]:
    shingles = _payload_signature_shingles(payload_bytes, content_type=content_type)
    signature: list[int] = []
    for seed in range(permutation_count):
        min_value = min(
            int.from_bytes(hashlib.sha256(f"{seed}:{shingle}".encode("utf-8")).digest()[:8], "big")
            for shingle in shingles
        )
        signature.append(min_value)
    return {
        "profile": "generated-site-crawler-payload-minhash-signature-v1",
        "algorithm": MINHASH_LSH_ALGORITHM,
        "shingle_count": len(shingles),
        "signature": signature,
    }


def _payload_signature_shingles(payload_bytes: bytes, *, content_type: str) -> list[str]:
    normalized = _normalized_payload_for_signature(payload_bytes, content_type=content_type)
    try:
        text = normalized.decode("utf-8").lower()
    except UnicodeDecodeError:
        digest = hashlib.sha256(normalized).hexdigest()
        return [f"bytes:{digest[index:index + 8]}" for index in range(0, max(len(digest) - 7, 1), 8)]
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isalnum():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    if not tokens:
        return [f"empty:{hashlib.sha256(normalized).hexdigest()}"]
    shingle_size = 5
    if len(tokens) < shingle_size:
        return [" ".join(tokens)]
    return [" ".join(tokens[index:index + shingle_size]) for index in range(0, len(tokens) - shingle_size + 1)]


def _payload_lsh_band_hashes(
    *,
    payload_bytes: bytes,
    content_type: str,
    permutation_count: int,
    band_count: int,
) -> list[tuple[int, str]]:
    minhash = _payload_minhash_signature(
        payload_bytes=payload_bytes,
        content_type=content_type,
        permutation_count=permutation_count,
    )
    signature_values = minhash["signature"]
    band_size = permutation_count // band_count
    band_hashes: list[tuple[int, str]] = []
    for band_index in range(band_count):
        start = band_index * band_size
        band_values = signature_values[start : start + band_size]
        band_hash = hashlib.sha256(
            f"{band_index}:".encode("ascii")
            + ",".join(str(value) for value in band_values).encode("ascii")
        ).hexdigest()
        band_hashes.append((band_index, band_hash))
    return band_hashes


def _existing_similar_payload_for_write(
    db: Session,
    *,
    site_crawler_id: int,
    payload_bytes: bytes,
    content_type: str,
    storage_policy: dict[str, object],
) -> tuple[GeneratedSiteCrawlerPayload, dict[str, object]] | None:
    permutation_count = _required_positive_int(
        storage_policy.get("minhash_permutation_count", DEFAULT_MINHASH_PERMUTATION_COUNT),
        field_name="storage_policy.minhash_permutation_count",
    )
    band_count = _required_positive_int(
        storage_policy.get("lsh_band_count", DEFAULT_LSH_BAND_COUNT),
        field_name="storage_policy.lsh_band_count",
    )
    candidate_limit = _required_positive_int(
        storage_policy.get("similarity_storage_skip_candidate_limit", 20),
        field_name="storage_policy.similarity_storage_skip_candidate_limit",
    )
    min_score = _ratio(
        storage_policy.get("similarity_storage_skip_min_score", 0.9),
        field_name="storage_policy.similarity_storage_skip_min_score",
    )
    band_hashes = _payload_lsh_band_hashes(
        payload_bytes=payload_bytes,
        content_type=content_type,
        permutation_count=permutation_count,
        band_count=band_count,
    )
    candidate_band_counts: dict[int, int] = {}
    for band_index, band_hash in band_hashes:
        band_query = db.query(GeneratedSiteCrawlerPayloadLshBand)
        if storage_policy.get("cross_crawler_similarity_storage_skip_enabled") is not True:
            band_query = band_query.filter(GeneratedSiteCrawlerPayloadLshBand.site_crawler_id == site_crawler_id)
        band_rows = (
            band_query
            .filter(GeneratedSiteCrawlerPayloadLshBand.band_index == band_index)
            .filter(GeneratedSiteCrawlerPayloadLshBand.band_hash == band_hash)
            .limit(candidate_limit + 1)
            .all()
        )
        for band_row in band_rows[:candidate_limit]:
            candidate_payload_id = _optional_positive_int(
                getattr(band_row, "payload_id", None),
                field_name="candidate_payload_id",
            )
            if candidate_payload_id is None:
                continue
            candidate_band_counts[candidate_payload_id] = candidate_band_counts.get(candidate_payload_id, 0) + 1
    if not candidate_band_counts:
        return None
    storage = build_artifact_storage()
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        return None
    candidate_ids = sorted(candidate_band_counts, key=lambda payload_id: (-candidate_band_counts[payload_id], payload_id))
    for candidate_payload_id in candidate_ids[:candidate_limit]:
        candidate_row = _payload_row_by_id(db, candidate_payload_id)
        blocker = _payload_similarity_read_blocker(
            payload_row=candidate_row,
            candidate_row=candidate_row,
            max_payload_bytes=_required_positive_int(
                storage_policy.get("max_payload_bytes"),
                field_name="storage_policy.max_payload_bytes",
            ),
        )
        if blocker is not None or candidate_row is None:
            continue
        try:
            candidate_bytes = get_bytes(str(getattr(candidate_row, "payload_storage_key")))
        except Exception:
            continue
        similarity_score = _payload_shingle_jaccard_similarity(
            payload_bytes,
            candidate_bytes,
            content_type=content_type,
            candidate_content_type=str(
                getattr(candidate_row, "payload_content_type", None) or "application/octet-stream"
            ),
        )
        if similarity_score < min_score:
            continue
        evidence = {
            "profile": "generated-site-crawler-payload-similarity-storage-gate-write-evidence-v1",
            "candidate_verification_evidence_only": False,
            "source": "write_time_lsh_candidate_payload_similarity",
            "duplicate_payload_id": getattr(candidate_row, "id", None),
            "duplicate_site_crawler_id": getattr(candidate_row, "site_crawler_id", None),
            "candidate_scope": (
                "cross_crawler"
                if getattr(candidate_row, "site_crawler_id", None) != site_crawler_id
                else "same_crawler"
            ),
            "cross_crawler_similarity_storage_skip_enabled": bool(
                storage_policy.get("cross_crawler_similarity_storage_skip_enabled", False)
            ),
            "similarity_score": similarity_score,
            "similarity_bucket": _similarity_score_bucket(similarity_score),
            "min_similarity_score": min_score,
            "shared_lsh_band_count": candidate_band_counts[candidate_payload_id],
            "lsh_band_count": band_count,
            "payload_storage_key_returned": False,
            "payload_body_returned": False,
            "payload_delete_decision": False,
        }
        return candidate_row, evidence
    return None


def _payload_shingle_jaccard_similarity(
    payload_bytes: bytes,
    candidate_bytes: bytes,
    *,
    content_type: str,
    candidate_content_type: str,
) -> float:
    payload_shingles = set(_payload_signature_shingles(payload_bytes, content_type=content_type))
    candidate_shingles = set(_payload_signature_shingles(candidate_bytes, content_type=candidate_content_type))
    if not payload_shingles and not candidate_shingles:
        return 1.0
    if not payload_shingles or not candidate_shingles:
        return 0.0
    intersection_count = len(payload_shingles & candidate_shingles)
    union_count = len(payload_shingles | candidate_shingles)
    if union_count <= 0:
        return 0.0
    return round(intersection_count / union_count, 4)


def _payload_row_by_id(db: Session, payload_id: int) -> GeneratedSiteCrawlerPayload | None:
    return db.query(GeneratedSiteCrawlerPayload).filter(GeneratedSiteCrawlerPayload.id == payload_id).one_or_none()


def _payload_similarity_read_blocker(
    *,
    payload_row: GeneratedSiteCrawlerPayload | None,
    candidate_row: GeneratedSiteCrawlerPayload | None,
    max_payload_bytes: int,
) -> str | None:
    if payload_row is None or candidate_row is None:
        return "payload_row_missing"
    if getattr(payload_row, "storage_decision", None) != "stored" or getattr(
        candidate_row,
        "storage_decision",
        None,
    ) != "stored":
        return "payload_not_stored"
    if not getattr(payload_row, "payload_storage_key", None) or not getattr(
        candidate_row,
        "payload_storage_key",
        None,
    ):
        return "payload_storage_key_missing"
    payload_size = _optional_non_negative_row_int(getattr(payload_row, "payload_size_bytes", None))
    candidate_size = _optional_non_negative_row_int(getattr(candidate_row, "payload_size_bytes", None))
    if payload_size is not None and payload_size > max_payload_bytes:
        return "payload_too_large"
    if candidate_size is not None and candidate_size > max_payload_bytes:
        return "candidate_payload_too_large"
    return None


def _similarity_score_bucket(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value >= 0.9:
        return "gte_0_90"
    if value >= 0.75:
        return "gte_0_75"
    if value >= 0.5:
        return "gte_0_50"
    if value > 0:
        return "gt_0"
    return "0"


def _payload_similarity_verification_status(similarity_score: float) -> str:
    if similarity_score >= 0.9:
        return "verified_high_similarity"
    if similarity_score >= 0.75:
        return "verified_likely_similarity"
    if similarity_score >= 0.5:
        return "verified_possible_similarity"
    return "verified_low_similarity"


def _existing_stored_payload_with_signature(
    db: Session,
    *,
    site_crawler_id: int | None,
    content_signature: str,
) -> GeneratedSiteCrawlerPayload | None:
    query = (
        db.query(GeneratedSiteCrawlerPayload)
        .filter(GeneratedSiteCrawlerPayload.content_signature == content_signature)
        .filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
    )
    if site_crawler_id is not None:
        query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == site_crawler_id)
    order_by = getattr(query, "order_by", None)
    if callable(order_by):
        query = order_by(GeneratedSiteCrawlerPayload.created_at.asc(), GeneratedSiteCrawlerPayload.id.asc())
    limit = getattr(query, "limit", None)
    if callable(limit):
        query = limit(1)
    all_rows = getattr(query, "all", None)
    if callable(all_rows):
        rows = all_rows()
        return rows[0] if rows else None
    return query.one_or_none()


def _existing_field_similar_payload_for_write(
    db: Session,
    *,
    site_crawler_id: int,
    normalized_provenance: dict[str, object] | None,
    storage_policy: dict[str, object],
) -> tuple[GeneratedSiteCrawlerPayload, dict[str, object]] | None:
    incoming_fields = _minimized_field_evidence_rows_from_provenance(normalized_provenance)
    if not incoming_fields:
        return None
    min_shared_count = _bounded_min_shared_field_digest_count(
        storage_policy.get("field_similarity_storage_skip_min_shared_fields", 2)
    )
    candidate_limit = _required_positive_int(
        storage_policy.get("field_similarity_storage_skip_candidate_limit", 20),
        field_name="storage_policy.field_similarity_storage_skip_candidate_limit",
    )
    include_cross_crawler = bool(storage_policy.get("cross_crawler_field_similarity_storage_skip_enabled", False))
    query = db.query(GeneratedSiteCrawlerPayload).filter(GeneratedSiteCrawlerPayload.storage_decision == "stored")
    if not include_cross_crawler:
        query = query.filter(GeneratedSiteCrawlerPayload.site_crawler_id == site_crawler_id)
    order_by = getattr(query, "order_by", None)
    if callable(order_by):
        query = order_by(GeneratedSiteCrawlerPayload.created_at.asc(), GeneratedSiteCrawlerPayload.id.asc())
    limit = getattr(query, "limit", None)
    if callable(limit):
        query = limit(candidate_limit + 1)
    rows = query.all()
    incoming_index = _field_digest_match_index(incoming_fields)
    best_match: tuple[int, GeneratedSiteCrawlerPayload, list[dict[str, object]]] | None = None
    for row in rows[:candidate_limit]:
        candidate_fields = _payload_minimized_field_evidence_rows(row)
        shared_fields = _shared_minimized_field_evidence(incoming_index, candidate_fields)
        shared_count = len(shared_fields)
        if shared_count < min_shared_count:
            continue
        if best_match is None or shared_count > best_match[0]:
            best_match = (shared_count, row, shared_fields[:10])
    if best_match is None:
        return None
    shared_count, duplicate_payload, shared_fields = best_match
    evidence = {
        "profile": "generated-site-crawler-payload-field-similarity-storage-gate-write-evidence-v1",
        "source": "write_time_minimized_field_evidence_digest_match",
        "candidate_scope": "cross_crawler"
        if getattr(duplicate_payload, "site_crawler_id", None) != site_crawler_id
        else "same_crawler",
        "duplicate_payload_id": getattr(duplicate_payload, "id", None),
        "duplicate_site_crawler_id": getattr(duplicate_payload, "site_crawler_id", None),
        "shared_field_digest_count": shared_count,
        "min_shared_field_digest_count": min_shared_count,
        "field_similarity_strength_bucket": _field_similarity_strength_bucket(shared_count),
        "field_similarity_storage_skip_enabled": True,
        "cross_crawler_field_similarity_storage_skip_enabled": include_cross_crawler,
        "candidate_limit": candidate_limit,
        "candidate_sample_truncated": len(rows) > candidate_limit,
        "shared_fields": shared_fields,
        "payload_storage_key_returned": False,
        "payload_body_returned": False,
        "raw_field_values_returned": False,
    }
    return duplicate_payload, evidence


def _minimized_field_evidence_rows_from_provenance(
    normalized_provenance: dict[str, object] | None,
) -> list[dict[str, object]]:
    if not isinstance(normalized_provenance, dict):
        return []
    fields: list[dict[str, object]] = []
    for key in FIELD_EVIDENCE_PROVENANCE_KEYS:
        evidence = normalized_provenance.get(key)
        if not isinstance(evidence, dict):
            continue
        if evidence.get("profile") != "generated-site-crawler-field-evidence-minimized-v1":
            continue
        for item in evidence.get("fields", []):
            if isinstance(item, dict):
                field = _compact_minimized_field_evidence_row(item)
                if field is not None:
                    fields.append(field)
    return fields


def _field_digest_match_index(fields: list[dict[str, object]]) -> dict[tuple[str, str], dict[str, object]]:
    index: dict[tuple[str, str], dict[str, object]] = {}
    for field in fields:
        field_hash = field.get("field_name_hash_prefix")
        value_digest = field.get("value_digest_prefix")
        if field_hash and value_digest:
            index[(str(field_hash), str(value_digest))] = field
    return index


def _shared_minimized_field_evidence(
    incoming_index: dict[tuple[str, str], dict[str, object]],
    candidate_fields: list[dict[str, object]],
) -> list[dict[str, object]]:
    shared: list[dict[str, object]] = []
    for candidate_field in candidate_fields:
        field_hash = candidate_field.get("field_name_hash_prefix")
        value_digest = candidate_field.get("value_digest_prefix")
        if not field_hash or not value_digest:
            continue
        incoming_field = incoming_index.get((str(field_hash), str(value_digest)))
        if incoming_field is None:
            continue
        shared.append(_serialize_shared_field_similarity_evidence(incoming_field, candidate_field))
    return shared


def _low_cardinality_value(value: object, *, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not text:
        return fallback
    if len(text) > 120:
        return "long_value"
    lowered = text.lower()
    if any(marker in lowered for marker in ("://", "\n", "\r", "\t", " ")):
        return "raw_like_value"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "non_token_value"
    return text


def _low_cardinality_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_low_cardinality_value(item, fallback="unknown") for item in value[:20]]


def _increment_count(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _severity_for_thresholds(value: int, *, warning_threshold: int, critical_threshold: int) -> str:
    if value >= critical_threshold:
        return "critical"
    if value >= warning_threshold:
        return "warning"
    return "ok"


def _validate_alert_threshold(value: int, *, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be >= 0")


def _template_noise_ratio_bucket(value: object) -> str:
    if value in (None, ""):
        return "missing"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "invalid"
    ratio = float(value)
    if ratio < 0 or ratio > 1:
        return "invalid"
    if ratio <= 0.1:
        return "lte_0_10"
    if ratio <= 0.25:
        return "lte_0_25"
    if ratio <= 0.5:
        return "lte_0_50"
    return "gt_0_50"


def _count_bucket(value: object) -> str:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return "unknown"
    if value == 0:
        return "0"
    if value <= 10:
        return "lte_10"
    if value <= 100:
        return "lte_100"
    if value <= 1000:
        return "lte_1000"
    return "gt_1000"


def _lsh_candidate_strength_bucket(shared_band_count: int) -> str:
    if shared_band_count <= 0:
        return "none"
    if shared_band_count == 1:
        return "single_band"
    if shared_band_count <= 3:
        return "multi_band_lte_3"
    return "multi_band_gt_3"


def _ratio_bucket(value: float | None) -> str:
    if value is None:
        return "unknown"
    if value <= 0:
        return "0"
    if value <= 0.25:
        return "lte_0_25"
    if value <= 0.5:
        return "lte_0_50"
    if value <= 0.75:
        return "lte_0_75"
    if value <= 1:
        return "lte_1_00"
    return "invalid"


def _lsh_candidate_review_status(
    *,
    shared_band_count: int,
    lsh_band_count: int | None,
    bucket_truncated: bool,
) -> str:
    if bucket_truncated:
        return "candidate_bucket_truncated_review_required"
    if shared_band_count <= 0:
        return "no_lsh_collision_evidence"
    if lsh_band_count is None:
        return "candidate_review_required_missing_lsh_band_count"
    if shared_band_count == 1:
        return "weak_single_band_collision"
    if shared_band_count >= max(2, lsh_band_count // 2):
        return "strong_multi_band_collision_review_candidate"
    return "multi_band_collision_review_candidate"


def _bounded_payload_similarity_read_bytes(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_payload_bytes must be a positive integer")
    if value < 1 or value > MAX_PAYLOAD_SIMILARITY_MAX_READ_BYTES:
        raise ValueError(
            f"max_payload_bytes must be between 1 and {MAX_PAYLOAD_SIMILARITY_MAX_READ_BYTES}"
        )
    return value


def _bounded_selector_patch_read_bytes(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_patch_bytes must be a positive integer")
    if value < 1 or value > MAX_SELECTOR_PATCH_MAX_READ_BYTES:
        raise ValueError(f"max_patch_bytes must be between 1 and {MAX_SELECTOR_PATCH_MAX_READ_BYTES}")
    return value


def _plain_hash_prefix(value: object, *, length: int = 16) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if len(text) < length:
        return None
    if all(character in "0123456789abcdef" for character in text[:length]):
        return text[:length]
    return None


def _digest_hash_prefix(value: object, *, length: int = 16) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text.removeprefix("sha256:")
    return _plain_hash_prefix(text, length=length)


def _stable_hash_prefix(value: str, *, length: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _bounded_frontier_payload_extraction_source_bytes(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_source_bytes must be a positive integer")
    if value < 1 or value > MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES:
        raise ValueError(
            f"max_source_bytes must be between 1 and {MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_SOURCE_BYTES}"
        )
    return value


def _bounded_frontier_payload_extraction_text_chars(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_text_chars must be a positive integer")
    if value < 1 or value > MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS:
        raise ValueError(
            f"max_text_chars must be between 1 and {MAX_FRONTIER_PAYLOAD_EXTRACTION_MAX_TEXT_CHARS}"
        )
    return value


def _source_capture_artifact(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    model = GetArtifact if capture_kind == "get" else PostArtifact if capture_kind == "post" else None
    if model is None:
        return None
    return db.query(model).filter(model.id == capture_id).filter(model.is_deleted.is_(False)).one_or_none()


def _frontier_payload_extraction_blocked_result(
    *,
    crawler_id: int,
    apply: bool,
    selected_candidate: dict[str, object],
    execution_status: str,
    source_byte_limit: int,
    text_char_limit: int,
    source_size_bytes: int | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {
        "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
        "site_crawler_id": crawler_id,
        "execution_status": execution_status,
        "apply": bool(apply),
        "selected_candidate": _compact_frontier_payload_candidate(selected_candidate),
        "source_byte_limit": source_byte_limit,
        "text_char_limit": text_char_limit,
        "payload_written": False,
        "payload_bytes_read": False,
        "payload_writer_result": None,
        "limitations": [
            "single_frontier_payload_candidate_only",
            "bounded_source_payload_read",
            "baseline_text_extractor_only",
            "not_ai_site_specific_extractor",
            "not_worker_claim",
            "not_background_daemon",
            "raw_urls_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
            "idempotency_key_not_returned",
        ],
    }
    if source_size_bytes is not None:
        result["source_size_bytes"] = source_size_bytes
    return result


def _compact_frontier_payload_candidate(candidate: dict[str, object]) -> dict[str, object]:
    return {
        "attempt_id": candidate.get("attempt_id"),
        "crawl_job_id": candidate.get("crawl_job_id"),
        "url_id": candidate.get("url_id"),
        "source_capture_kind": candidate.get("source_capture_kind"),
        "source_capture_id": candidate.get("source_capture_id"),
        "generated_run_id": candidate.get("generated_run_id"),
        "candidate_status": candidate.get("candidate_status"),
        "idempotency_key_hash_prefix": candidate.get("idempotency_key_hash_prefix"),
        "idempotency_key_returned": False,
    }


def _payload_extraction_work_item_queue_key(crawler_id: int, candidate: dict[str, object]) -> str:
    raw = (
        f"generated-site-crawler-payload-extraction:{crawler_id}:"
        f"attempt:{candidate.get('attempt_id')}:"
        f"capture:{candidate.get('source_capture_kind')}:{candidate.get('source_capture_id')}:"
        f"run:{candidate.get('generated_run_id')}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _payload_extraction_worker_lease_metadata(
    row: GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    *,
    event_status: str,
    observed_at: datetime,
    previous_generation: int | None = None,
    previous_status: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-metadata-v1",
        "last_event": event_status,
        "observed_at": observed_at.isoformat(),
        "worker_id_hash_prefix": getattr(row, "worker_id_hash_prefix", None),
        "worker_group": getattr(row, "worker_group", None),
        "lease_generation": getattr(row, "lease_generation", None),
        "previous_generation": previous_generation,
        "previous_status": previous_status,
        "status": getattr(row, "status", None),
        "expires_at": _datetime_iso(getattr(row, "expires_at", None)),
        "raw_worker_identity_persisted": True,
        "raw_worker_identity_returned": False,
    }


def _payload_extraction_worker_lease_response(
    row: GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    *,
    profile: str,
    result_field: str,
    result: str,
    observed_at: datetime,
    previous_generation: int | None = None,
    previous_status: str | None = None,
) -> dict[str, object]:
    return {
        "profile": profile,
        "source": "generated_site_crawler_payload_extraction_worker_leases",
        result_field: result,
        "worker_lease_id": getattr(row, "id", None),
        "worker_id_hash_prefix": getattr(row, "worker_id_hash_prefix", None),
        "worker_group": getattr(row, "worker_group", None),
        "lease_generation": getattr(row, "lease_generation", None),
        "previous_generation": previous_generation,
        "previous_status": previous_status,
        "status": getattr(row, "status", None),
        "observed_at": observed_at.isoformat(),
        "acquired_at": _datetime_iso(getattr(row, "acquired_at", None)),
        "renewed_at": _datetime_iso(getattr(row, "renewed_at", None)),
        "expires_at": _datetime_iso(getattr(row, "expires_at", None)),
        "lease_duration_seconds": getattr(row, "lease_duration_seconds", None),
        "heartbeat_interval_seconds": getattr(row, "heartbeat_interval_seconds", None),
        "transition_count": getattr(row, "transition_count", None),
        "raw_worker_identity_returned": False,
        "execution_policy": {
            "lease_mutation": True,
            "work_item_claim": False,
            "worker_process_probe": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "generated_site_crawler_payload_extraction_worker_lease_liveness_only",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_autoscaler",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
        ],
    }


def _payload_extraction_worker_lease_not_active_response(
    *,
    profile: str,
    result_field: str,
    worker_id: str,
    worker_group: str,
    lease_generation: int,
    observed_at: datetime,
) -> dict[str, object]:
    return {
        "profile": profile,
        "source": "generated_site_crawler_payload_extraction_worker_leases",
        result_field: "not_active",
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "worker_group": worker_group,
        "lease_generation": lease_generation,
        "observed_at": observed_at.isoformat(),
        "raw_worker_identity_returned": False,
        "execution_policy": {
            "lease_mutation": False,
            "work_item_claim": False,
            "worker_process_probe": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "matching_active_worker_lease_required",
            "worker_lease_liveness_only",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
        ],
    }


def _payload_extraction_worker_lease_matches(
    row: GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    *,
    worker_id: str,
    worker_group: str,
    lease_generation: int,
    now: datetime,
    require_unexpired: bool = True,
) -> bool:
    if getattr(row, "worker_id", None) != worker_id:
        return False
    if getattr(row, "worker_group", None) != worker_group:
        return False
    if int(getattr(row, "lease_generation", 0) or 0) != lease_generation:
        return False
    if getattr(row, "status", None) != "active":
        return False
    expires_at = getattr(row, "expires_at", None)
    if require_unexpired and (not isinstance(expires_at, datetime) or expires_at <= now):
        return False
    return True


def _payload_extraction_worker_lease_profile(
    row: GeneratedSiteCrawlerPayloadExtractionWorkerLease,
    *,
    now: datetime,
) -> dict[str, object]:
    status = str(getattr(row, "status", None) or "unknown")
    expires_at = getattr(row, "expires_at", None)
    renewed_at = getattr(row, "renewed_at", None)
    heartbeat_interval = int(getattr(row, "heartbeat_interval_seconds", 0) or 0)
    seconds_until_expiry = int((expires_at - now).total_seconds()) if isinstance(expires_at, datetime) else None
    if status == "active" and isinstance(expires_at, datetime) and expires_at > now:
        liveness = "expiring_soon" if heartbeat_interval > 0 and seconds_until_expiry <= heartbeat_interval else "active"
        renewable = True
    elif status == "active":
        liveness = "expired_active"
        renewable = False
    else:
        liveness = status
        renewable = False
    return {
        "worker_lease_id": getattr(row, "id", None),
        "worker_id_hash_prefix": getattr(row, "worker_id_hash_prefix", None)
        or _stable_hash_prefix(str(getattr(row, "worker_id", "") or "")),
        "worker_group": getattr(row, "worker_group", None),
        "lease_generation": getattr(row, "lease_generation", None),
        "status": status,
        "liveness": liveness,
        "renewable": renewable,
        "renewed_at": renewed_at.isoformat() if isinstance(renewed_at, datetime) else None,
        "expires_at": expires_at.isoformat() if isinstance(expires_at, datetime) else None,
        "seconds_until_expiry": seconds_until_expiry,
        "heartbeat_interval_seconds": heartbeat_interval,
        "transition_count": getattr(row, "transition_count", None),
        "raw_worker_identity_returned": False,
    }


def _serialize_payload_extraction_work_item(
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem,
    *,
    enqueue_status: str | None = None,
) -> dict[str, object]:
    payload = {
        "work_item_id": getattr(row, "id", None),
        "queue_key_hash_prefix": _stable_hash_prefix(str(getattr(row, "queue_key", ""))),
        "site_crawler_id": getattr(row, "site_crawler_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "attempt_id": getattr(row, "attempt_id", None),
        "crawl_job_id": getattr(row, "crawl_job_id", None),
        "url_id": getattr(row, "url_id", None),
        "source_capture_kind": getattr(row, "source_capture_kind", None),
        "source_capture_id": getattr(row, "source_capture_id", None),
        "status": getattr(row, "status", None),
        "attempt_count": getattr(row, "attempt_count", None),
        "max_attempts": getattr(row, "max_attempts", None),
        "next_attempt_at": _datetime_iso(getattr(row, "next_attempt_at", None)),
        "lease_expires_at": _datetime_iso(getattr(row, "lease_expires_at", None)),
        "claim_token_hash_prefix": _plain_hash_prefix(getattr(row, "claim_token_hash", None)),
        "raw_queue_key_returned": False,
        "raw_claim_token_returned": False,
    }
    if enqueue_status is not None:
        payload["enqueue_status"] = enqueue_status
    return payload


def _payload_extraction_worker_fleet_sample(worker_hash: str) -> dict[str, object]:
    return {
        "worker_id_hash_prefix": worker_hash,
        "worker_state": "unknown",
        "worker_observation_sources": [],
        "claimed_work_item_count": 0,
        "active_heartbeat_count": 0,
        "stale_heartbeat_count": 0,
        "missing_heartbeat_count": 0,
        "expired_lease_count": 0,
        "worker_lease_profile_observed": False,
        "worker_lease_liveness": None,
        "worker_lease_status": None,
        "worker_group": None,
        "lease_generation": None,
        "seconds_until_expiry": None,
        "raw_worker_identity_returned": False,
    }


def _payload_extraction_work_item_claim_response(
    *,
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem | None,
    claim_next_result: str,
    worker_id: str,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    lease_expires_at: datetime,
    visibility_timeout_seconds: int,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_CLAIM_PROFILE,
        "source": "generated_site_crawler_payload_extraction_work_items",
        "claim_next_result": claim_next_result,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "claim_token": claim_token,
        "claim_token_returned_once": claim_token is not None,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claimed_at": claimed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "work_item": _serialize_payload_extraction_work_item(row) if row is not None else None,
        "limitations": [
            "generated_site_crawler_payload_extraction_work_item_claim_next",
            "single_work_item_claim",
            "row_lock_skip_locked",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "not_payload_extractor",
            "not_payload_writer",
            "not_claim_completion",
            "not_reclaim",
            "raw_urls_not_returned",
            "idempotency_key_not_returned",
        ],
    }


def _payload_extraction_work_item_claim_guard(
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem,
    *,
    worker_id: str,
    claim_token: str,
    now: datetime,
) -> str:
    if getattr(row, "status", None) != "claimed":
        return "not_claimed"
    if getattr(row, "claimed_by", None) != worker_id:
        return "worker_mismatch"
    claim_token_hash = getattr(row, "claim_token_hash", None)
    if not isinstance(claim_token_hash, str) or not claim_token_hash:
        return "missing_claim_token_hash"
    if hashlib.sha256(claim_token.encode("utf-8")).hexdigest() != claim_token_hash:
        return "claim_token_mismatch"
    lease_expires_at = getattr(row, "lease_expires_at", None)
    if not isinstance(lease_expires_at, datetime):
        return "missing_lease"
    if lease_expires_at <= now:
        return "lease_expired"
    return "active"


def _compact_payload_extraction_completion_summary(value: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    summary: dict[str, object] = {}
    for key in (
        "profile",
        "result_status",
        "error_kind",
        "payload_storage_decision",
        "payload_id",
        "payload_written",
        "payload_bytes_read",
        "source_capture_kind",
        "source_capture_id",
    ):
        item = value.get(key)
        if isinstance(item, (str, int, bool)) or item is None:
            summary[key] = item
    return summary


def _payload_extraction_work_item_json(
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem,
    *,
    result_status: str | None,
    completion_summary: dict[str, object],
    worker_id: str | None,
    claim_token_hash_prefix: str | None,
    completed_at: datetime,
) -> dict[str, object]:
    existing = getattr(row, "work_item_json", None)
    payload = existing if isinstance(existing, dict) else {}
    payload = {key: value for key, value in payload.items() if key != "active_claim"}
    payload["last_result"] = {
        "profile": "generated-site-crawler-payload-extraction-work-item-result-v1",
        "status": result_status,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id) if worker_id else None,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "completed_at": completed_at.isoformat(),
        "summary": completion_summary,
        "raw_claim_token_persisted": False,
        "raw_urls_returned": False,
    }
    return payload


def _payload_extraction_work_item_json_with_event(
    metadata: object,
    *,
    event_name: str,
    event_metadata: dict[str, object],
) -> dict[str, object]:
    payload = dict(metadata) if isinstance(metadata, dict) else {}
    payload[event_name] = event_metadata
    return payload


def _compact_payload_extraction_heartbeat_progress(value: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    compact: dict[str, object] = {}
    allowed_string_fields = {
        "phase",
        "execution_status",
        "payload_storage_decision",
        "source_capture_kind",
    }
    allowed_bool_fields = {"payload_bytes_read", "payload_written", "apply"}
    allowed_int_fields = {"source_capture_id", "payload_size_bytes", "text_char_count"}
    for key in sorted(value):
        if key in allowed_string_fields:
            token = _optional_low_cardinality_token(value.get(key), field_name=f"progress_summary.{key}", max_length=64)
            if token is not None:
                compact[key] = token
        elif key in allowed_bool_fields and isinstance(value.get(key), bool):
            compact[key] = value[key]
        elif key in allowed_int_fields and isinstance(value.get(key), int) and not isinstance(value.get(key), bool):
            compact[key] = max(0, int(value[key]))
        if len(compact) >= 8:
            break
    return compact


def _payload_extraction_work_item_heartbeat_response(
    *,
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem | None,
    heartbeat_result: str,
    worker_id: str,
    worker_stage: str,
    heartbeat_at: datetime,
    progress_summary: dict[str, object],
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_HEARTBEAT_PROFILE,
        "source": "generated_site_crawler_payload_extraction_work_items",
        "heartbeat_result": heartbeat_result,
        "work_item_id": getattr(row, "id", None) if row is not None else None,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "worker_stage": worker_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "progress_summary": progress_summary,
        "work_item": _serialize_payload_extraction_work_item(row) if row is not None else None,
        "execution_policy": {
            "heartbeat_only": True,
            "claim_token_required": True,
            "claim_token_hash_only_verified": heartbeat_result == "recorded",
            "payload_bytes_read": False,
            "payload_written": False,
            "lease_renewal": False,
            "raw_worker_identity_returned": False,
            "raw_claim_token_persisted": False,
        },
        "limitations": [
            "heartbeat_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_progress_only",
            "not_payload_extractor",
            "not_payload_writer",
            "not_claim_renewal",
            "not_worker_process_probe",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
            "raw_claim_token_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
        ],
    }


def _payload_extraction_work_item_renewal_response(
    *,
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem | None,
    renewal_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    renewed_at: datetime,
    lease_expires_at: object,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_RENEWAL_PROFILE,
        "source": "generated_site_crawler_payload_extraction_work_items",
        "renewal_result": renewal_result,
        "work_item_id": getattr(row, "id", None) if row is not None else None,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "renewed_at": renewed_at.isoformat(),
        "lease_expires_at": _datetime_iso(lease_expires_at),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "work_item": _serialize_payload_extraction_work_item(row) if row is not None else None,
        "execution_policy": {
            "renewal_only": True,
            "claim_token_required": True,
            "claim_token_hash_only_verified": renewal_result == "renewed",
            "payload_bytes_read": False,
            "payload_written": False,
            "raw_worker_identity_returned": False,
            "raw_claim_token_persisted": False,
        },
        "limitations": [
            "renewal_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_payload_extractor",
            "not_payload_writer",
            "not_background_heartbeat_loop",
            "not_worker_process_probe",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
            "raw_claim_token_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
        ],
    }


def _payload_extraction_work_item_last_heartbeat(
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem,
) -> dict[str, object] | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    heartbeat = metadata.get("last_heartbeat")
    if not isinstance(heartbeat, dict):
        return None
    heartbeat_at = _parse_iso_datetime(heartbeat.get("heartbeat_at"))
    if heartbeat_at is None:
        return None
    return {
        "heartbeat_at": heartbeat_at,
        "worker_stage": _optional_liveness_token(heartbeat.get("worker_stage"), max_length=32),
    }


def _optional_liveness_token(value: object, *, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > max_length:
        return None
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return None
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return None
    return text


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _seconds_age_bucket(value: int | None) -> str:
    if value is None:
        return "unknown"
    if value < 60:
        return "lt_1m"
    if value < 300:
        return "lt_5m"
    if value < 900:
        return "lt_15m"
    if value < 3600:
        return "lt_1h"
    return "gte_1h"


def _bounded_payload_extraction_liveness_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be between 1 and 10000")
    if value < 1 or value > 10_000:
        raise ValueError("limit must be between 1 and 10000")
    return value


def _payload_extraction_work_item_completion_response(
    *,
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem | None,
    completion_result: str,
    worker_id: str,
    completed_at: datetime,
    claim_token_hash_prefix: str | None,
) -> dict[str, object]:
    return {
        "profile": GENERATED_SITE_CRAWLER_PAYLOAD_EXTRACTION_WORK_ITEM_COMPLETION_PROFILE,
        "source": "generated_site_crawler_payload_extraction_work_items",
        "completion_result": completion_result,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "completed_at": completed_at.isoformat(),
        "work_item": _serialize_payload_extraction_work_item(row) if row is not None else None,
        "execution_policy": {
            "token_checked_completion": completion_result in {"completed", "failed", "retry"},
            "claim_token_hash_only_verified": completion_result in {"completed", "failed", "retry"},
            "raw_claim_token_persisted": False,
            "payload_bytes_read": False,
            "payload_written": False,
        },
        "limitations": [
            "generated_site_crawler_payload_extraction_work_item_completion",
            "token_checked_completion",
            "claim_token_hash_only_verified",
            "not_payload_extractor",
            "not_payload_writer",
            "not_worker_heartbeat",
            "not_reclaim",
            "raw_urls_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
            "raw_claim_token_not_returned",
        ],
    }


def _payload_extraction_work_item_candidate(row: GeneratedSiteCrawlerPayloadExtractionWorkItem) -> dict[str, object]:
    candidate = {
        "attempt_id": getattr(row, "attempt_id", None),
        "crawl_job_id": getattr(row, "crawl_job_id", None),
        "url_id": getattr(row, "url_id", None),
        "source_capture_kind": getattr(row, "source_capture_kind", None),
        "source_capture_id": getattr(row, "source_capture_id", None),
        "generated_run_id": getattr(row, "generated_run_id", None),
        "candidate_status": "ready_for_payload_extraction",
    }
    raw_key = (
        f"generated-site-crawler:{getattr(row, 'site_crawler_id', None)}:frontier-attempt:"
        f"{candidate['attempt_id']}:capture:{candidate['source_capture_kind']}:{candidate['source_capture_id']}:"
        f"run:{candidate['generated_run_id']}"
    )
    candidate["idempotency_key_hash_prefix"] = _stable_hash_prefix(raw_key)
    candidate["idempotency_key_returned"] = False
    return candidate


def _frontier_payload_extraction_write_candidate_result(
    service: GeneratedSiteCrawlerService,
    db: Session,
    *,
    crawler_id: int,
    selected_candidate: dict[str, object],
    source_byte_limit: int,
    text_char_limit: int,
    apply: bool,
    work_item_execution: bool = False,
) -> dict[str, object]:
    capture_kind = str(selected_candidate["source_capture_kind"])
    capture_id = _required_positive_int(selected_candidate.get("source_capture_id"), field_name="source_capture_id")
    generated_run_id = _required_positive_int(
        selected_candidate.get("generated_run_id"),
        field_name="generated_run_id",
    )
    artifact = _source_capture_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
    if artifact is None:
        return _frontier_payload_extraction_blocked_result(
            crawler_id=crawler_id,
            apply=apply,
            selected_candidate=selected_candidate,
            execution_status="blocked_missing_source_artifact",
            source_byte_limit=source_byte_limit,
            text_char_limit=text_char_limit,
        )
    storage_path = getattr(artifact, "storage_path", None)
    if not isinstance(storage_path, str) or not storage_path.strip():
        return _frontier_payload_extraction_blocked_result(
            crawler_id=crawler_id,
            apply=apply,
            selected_candidate=selected_candidate,
            execution_status="blocked_missing_source_storage_path",
            source_byte_limit=source_byte_limit,
            text_char_limit=text_char_limit,
        )
    source_size = getattr(artifact, "size_bytes", None)
    if isinstance(source_size, int) and source_size > source_byte_limit:
        return _frontier_payload_extraction_blocked_result(
            crawler_id=crawler_id,
            apply=apply,
            selected_candidate=selected_candidate,
            execution_status="blocked_source_artifact_too_large",
            source_byte_limit=source_byte_limit,
            text_char_limit=text_char_limit,
            source_size_bytes=source_size,
        )
    storage = build_artifact_storage()
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise ValueError("artifact storage backend must implement get_bytes")
    source_bytes = get_bytes(storage_path)
    if len(source_bytes) > source_byte_limit:
        return _frontier_payload_extraction_blocked_result(
            crawler_id=crawler_id,
            apply=apply,
            selected_candidate=selected_candidate,
            execution_status="blocked_source_payload_too_large",
            source_byte_limit=source_byte_limit,
            text_char_limit=text_char_limit,
            source_size_bytes=len(source_bytes),
        )
    crawler = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == crawler_id).one_or_none()
    source_digest = f"sha256:{hashlib.sha256(source_bytes).hexdigest()}"
    extracted = _frontier_capture_useful_payload(
        source_bytes,
        crawler=crawler,
        capture_kind=capture_kind,
        capture_id=capture_id,
        source_digest=source_digest,
        max_text_chars=text_char_limit,
    )
    idempotency_key = (
        f"generated-site-crawler:{crawler_id}:frontier-attempt:"
        f"{selected_candidate.get('attempt_id')}:capture:{capture_kind}:{capture_id}:run:{generated_run_id}"
    )
    extraction_summary = {
        "profile": extracted["profile"],
        "source_capture_kind": capture_kind,
        "source_capture_id": capture_id,
        "source_digest_prefix": source_digest.removeprefix("sha256:")[:16],
        "source_size_bytes": len(source_bytes),
        "payload_size_bytes": len(extracted["payload"]),
        "extracted_text_char_count": extracted["text_char_count"],
        "field_count": extracted["field_count"],
        "matched_field_count": extracted["matched_field_count"],
        "field_coverage_ratio": extracted["field_coverage_ratio"],
        "truncated": extracted["truncated"],
        "idempotency_key_hash_prefix": _stable_hash_prefix(idempotency_key),
        "idempotency_key_returned": False,
    }
    if not apply:
        return {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
            "site_crawler_id": crawler_id,
            "execution_status": "dry_run_ready",
            "apply": False,
            "selected_candidate": _compact_frontier_payload_candidate(selected_candidate),
            "extraction_summary": extraction_summary,
            "payload_written": False,
            "payload_bytes_read": True,
            "payload_writer_result": None,
            "work_item_execution": work_item_execution,
            "limitations": _frontier_payload_extraction_write_limitations(
                apply=False,
                work_item_execution=work_item_execution,
            ),
        }
    writer_result = service.record_useful_payload(
        db,
        crawler_id=crawler_id,
        generated_run_id=generated_run_id,
        payload=extracted["payload"],
        content_type="application/json",
        idempotency_key=idempotency_key,
        source_capture_kind=capture_kind,
        source_capture_id=capture_id,
        source_response_digest=source_digest,
        provenance={
            "profile": "generated-site-crawler-frontier-payload-extraction-provenance-v1",
            "source_capture_kind": capture_kind,
            "source_capture_id": capture_id,
            "source_digest": source_digest,
            "source_digest_prefix": source_digest.removeprefix("sha256:")[:16],
            "source_size_bytes": len(source_bytes),
            "extractor": extracted["profile"],
            "extracted_text_digest": extracted["text_digest"],
            "extracted_text_char_count": extracted["text_char_count"],
            "field_count": extracted["field_count"],
            "matched_field_count": extracted["matched_field_count"],
            "field_evidence": extracted["field_evidence"],
            "truncated": extracted["truncated"],
            "raw_source_payload_persisted": False,
            "raw_url_returned": False,
        },
    )
    return {
        "profile": GENERATED_SITE_CRAWLER_FRONTIER_PAYLOAD_EXTRACTION_WRITE_PROFILE,
        "site_crawler_id": crawler_id,
        "execution_status": "payload_writer_called",
        "apply": True,
        "selected_candidate": _compact_frontier_payload_candidate(selected_candidate),
        "extraction_summary": extraction_summary,
        "payload_written": writer_result.get("storage_decision") == "stored",
        "payload_bytes_read": True,
        "payload_writer_result": writer_result,
        "work_item_execution": work_item_execution,
        "limitations": _frontier_payload_extraction_write_limitations(
            apply=True,
            work_item_execution=work_item_execution,
        ),
    }


def _frontier_payload_extraction_write_limitations(*, apply: bool, work_item_execution: bool) -> list[str]:
    return [
        "single_frontier_payload_candidate_only",
        "bounded_source_payload_read",
        "extractor_profile_reported_in_summary",
        "dry_run_only" if not apply else "explicit_apply_required",
        "uses_claimed_work_item" if work_item_execution else "not_worker_claim",
        "not_background_daemon",
        "raw_urls_not_returned",
        "source_payload_bytes_not_returned",
        "extracted_payload_body_not_returned",
        "idempotency_key_not_returned",
    ]


def _payload_extraction_work_item_process_response(
    *,
    row: GeneratedSiteCrawlerPayloadExtractionWorkItem | None,
    process_result: str,
    worker_id: str,
    processed_at: datetime,
    extraction_result: dict[str, object] | None,
    completion: dict[str, object] | None,
    error_kind: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-payload-extraction-work-item-process-claimed-v1",
        "source": "generated_site_crawler_payload_extraction_work_items",
        "process_result": process_result,
        "worker_id_hash_prefix": _stable_hash_prefix(worker_id),
        "processed_at": processed_at.isoformat(),
        "work_item": _serialize_payload_extraction_work_item(row) if row is not None else None,
        "extraction_result": extraction_result,
        "completion": completion,
        "error_kind": error_kind,
        "execution_policy": {
            "claim_token_required": True,
            "claim_token_hash_only_verified": process_result
            not in {"not_found", "worker_mismatch", "claim_token_mismatch", "lease_expired"},
            "reads_source_payload_bytes": extraction_result is not None,
            "writes_payload": bool(extraction_result and extraction_result.get("apply") is True),
            "completes_work_item": completion is not None,
        },
        "limitations": [
            "generated_site_crawler_payload_extraction_work_item_process_claimed",
            "single_claimed_work_item_only",
            "baseline_text_extractor_only",
            "not_ai_site_specific_extractor",
            "not_worker_heartbeat",
            "not_background_daemon",
            "raw_urls_not_returned",
            "source_payload_bytes_not_returned",
            "extracted_payload_body_not_returned",
            "raw_claim_token_not_returned",
        ],
    }


def _frontier_capture_useful_payload(
    source_bytes: bytes,
    *,
    crawler: GeneratedSiteCrawler | None,
    capture_kind: str,
    capture_id: int,
    source_digest: str,
    max_text_chars: int,
) -> dict[str, object]:
    schema_fields = _frontier_payload_schema_fields(
        getattr(crawler, "field_schema_json", None) if crawler is not None else None
    )
    if not schema_fields:
        return _baseline_frontier_capture_useful_payload(
            source_bytes,
            capture_kind=capture_kind,
            capture_id=capture_id,
            source_digest=source_digest,
            max_text_chars=max_text_chars,
        )
    return _schema_guided_frontier_capture_useful_payload(
        source_bytes,
        crawler=crawler,
        schema_fields=schema_fields,
        capture_kind=capture_kind,
        capture_id=capture_id,
        source_digest=source_digest,
        max_text_chars=max_text_chars,
    )


def _baseline_frontier_capture_useful_payload(
    source_bytes: bytes,
    *,
    capture_kind: str,
    capture_id: int,
    source_digest: str,
    max_text_chars: int,
) -> dict[str, object]:
    decoded = source_bytes.decode("utf-8", errors="replace")
    text = _compact_visible_text(decoded)
    truncated = len(text) > max_text_chars
    if truncated:
        text = text[:max_text_chars].rstrip()
    text_digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    payload = json.dumps(
        {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_BASELINE_PAYLOAD_EXTRACTION_PROFILE,
            "source_capture": {
                "kind": capture_kind,
                "id": capture_id,
                "digest_prefix": source_digest.removeprefix("sha256:")[:16],
            },
            "extractor": "baseline-visible-text-v1",
            "text": text,
            "text_digest": text_digest,
            "text_char_count": len(text),
            "truncated": truncated,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "profile": GENERATED_SITE_CRAWLER_FRONTIER_BASELINE_PAYLOAD_EXTRACTION_PROFILE,
        "payload": payload,
        "text_digest": text_digest,
        "text_char_count": len(text),
        "field_count": 0,
        "matched_field_count": 0,
        "field_coverage_ratio": None,
        "field_evidence": [],
        "truncated": truncated,
    }


def _schema_guided_frontier_capture_useful_payload(
    source_bytes: bytes,
    *,
    crawler: GeneratedSiteCrawler | None,
    schema_fields: list[dict[str, str]],
    capture_kind: str,
    capture_id: int,
    source_digest: str,
    max_text_chars: int,
) -> dict[str, object]:
    decoded = source_bytes.decode("utf-8", errors="replace")
    html_index = _SimpleHtmlElementIndex.from_html(decoded)
    text = _compact_visible_text(decoded)
    truncated = len(text) > max_text_chars
    if truncated:
        text = text[:max_text_chars].rstrip()
    text_digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    extracted_fields: list[dict[str, object]] = []
    field_evidence: list[dict[str, object]] = []
    for field in schema_fields[:50]:
        field_name = field["name"]
        value = _schema_guided_field_value(html_index, field_name=field_name, selector=field.get("selector"))
        present = bool(value)
        value_digest = "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest() if present else None
        field_hash_prefix = _stable_hash_prefix(field_name)
        extracted_fields.append(
            {
                "name": field_name,
                "name_hash_prefix": field_hash_prefix,
                "selector_hash_prefix": _stable_hash_prefix(field["selector"]) if field.get("selector") else None,
                "present": present,
                "value": value if present else None,
                "value_digest": value_digest,
                "value_char_count": len(value) if present else 0,
            }
        )
        field_evidence.append(
            {
                "field_name": field_name,
                "field_name_hash_prefix": field_hash_prefix,
                "selector_hash_prefix": _stable_hash_prefix(field["selector"]) if field.get("selector") else None,
                "present": present,
                "value_digest_prefix": value_digest.removeprefix("sha256:")[:16] if value_digest else None,
                "value_length_bucket": _count_bucket(len(value) if present else 0),
            }
        )
    matched_field_count = sum(1 for field in extracted_fields if field.get("present") is True)
    field_coverage_ratio = round(matched_field_count / len(extracted_fields), 4) if extracted_fields else None
    payload = json.dumps(
        {
            "profile": GENERATED_SITE_CRAWLER_FRONTIER_SCHEMA_GUIDED_PAYLOAD_EXTRACTION_PROFILE,
            "source_capture": {
                "kind": capture_kind,
                "id": capture_id,
                "digest_prefix": source_digest.removeprefix("sha256:")[:16],
            },
            "extractor": "schema-guided-site-payload-v1",
            "schema_version": _expected_schema_version(crawler),
            "selector_version": _expected_selector_version(crawler),
            "fields": extracted_fields,
            "field_count": len(extracted_fields),
            "matched_field_count": matched_field_count,
            "field_coverage_ratio": field_coverage_ratio,
            "fallback_visible_text_digest": text_digest,
            "fallback_visible_text_char_count": len(text),
            "fallback_visible_text_truncated": truncated,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "profile": GENERATED_SITE_CRAWLER_FRONTIER_SCHEMA_GUIDED_PAYLOAD_EXTRACTION_PROFILE,
        "payload": payload,
        "text_digest": text_digest,
        "text_char_count": len(text),
        "field_count": len(extracted_fields),
        "matched_field_count": matched_field_count,
        "field_coverage_ratio": field_coverage_ratio,
        "field_evidence": field_evidence,
        "truncated": truncated,
    }


def _frontier_payload_schema_fields(field_schema: object) -> list[dict[str, str]]:
    if not isinstance(field_schema, dict):
        return []
    fields = field_schema.get("fields")
    selectors = field_schema.get("selectors")
    candidates: list[dict[str, str]] = []
    if isinstance(fields, list):
        for item in fields:
            candidates.extend(_schema_field_candidates_from_item(item, selectors=selectors))
    elif isinstance(fields, dict):
        for name, item in fields.items():
            candidates.extend(_schema_field_candidates_from_item(item, selectors=selectors, fallback_name=name))
    for key, value in field_schema.items():
        if key in {"profile", "schema_version", "selector_version", "selectors_version", "version", "fields", "selectors"}:
            continue
        if isinstance(value, dict) and any(selector_key in value for selector_key in ("selector", "css_selector", "css")):
            candidates.extend(_schema_field_candidates_from_item(value, selectors=selectors, fallback_name=key))
    deduped: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in candidates:
        name = candidate.get("name", "").strip()
        if not name or len(name) > 80 or name in seen:
            continue
        seen.add(name)
        deduped.append(candidate)
        if len(deduped) >= 50:
            break
    return deduped


def _schema_field_candidates_from_item(
    item: object,
    *,
    selectors: object,
    fallback_name: object | None = None,
) -> list[dict[str, str]]:
    if isinstance(item, str):
        name = item.strip()
        selector = _selector_for_field_name(name, selectors)
        return [{"name": name, "selector": selector}] if name else []
    if not isinstance(item, dict):
        return []
    name_value = item.get("name") or item.get("field") or item.get("field_name") or fallback_name
    if not isinstance(name_value, str) or not name_value.strip():
        return []
    name = name_value.strip()
    selector_value = (
        item.get("selector")
        or item.get("css_selector")
        or item.get("css")
        or _selector_for_field_name(name, selectors)
    )
    selector = selector_value.strip() if isinstance(selector_value, str) else ""
    return [{"name": name, "selector": selector}]


def _selector_for_field_name(name: str, selectors: object) -> str:
    if isinstance(selectors, dict):
        value = selectors.get(name)
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, dict):
            for key in ("selector", "css_selector", "css"):
                item = value.get(key)
                if isinstance(item, str):
                    return item.strip()
    return ""


def _schema_guided_field_value(
    html_index: "_SimpleHtmlElementIndex",
    *,
    field_name: str,
    selector: str | None,
) -> str:
    if selector:
        value = html_index.first_text(selector)
        if value:
            return value
    normalized = field_name.strip().lower().replace("_", "-")
    if normalized in {"title", "headline", "name"}:
        return html_index.first_text("h1") or html_index.first_text("title")
    if normalized in {"description", "summary"}:
        return html_index.first_attr("meta[name=description]", "content") or html_index.first_text("p")
    if normalized in {"body", "content", "article"}:
        return html_index.first_text("article") or html_index.first_text("main") or html_index.first_text("body")
    return ""


def _frontier_payload_extractor_limitation_markers(profile: object) -> list[str]:
    if profile == GENERATED_SITE_CRAWLER_FRONTIER_SCHEMA_GUIDED_PAYLOAD_EXTRACTION_PROFILE:
        return [
            "schema_guided_site_specific_extractor",
            "not_llm_runtime_extractor",
            "not_autonomous_ai_extractor",
        ]
    return [
        "baseline_text_extractor_only",
        "not_ai_site_specific_extractor",
    ]


class _SimpleHtmlElementIndex(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[dict[str, object]] = []
        self.elements: list[dict[str, object]] = []

    @classmethod
    def from_html(cls, decoded: str) -> "_SimpleHtmlElementIndex":
        parser = cls()
        parser.feed(decoded)
        while parser._stack:
            parser.elements.append(parser._stack.pop())
        return parser

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        item = {
            "tag": tag.lower(),
            "attrs": {key.lower(): value or "" for key, value in attrs},
            "text_parts": [],
        }
        self._stack.append(item)
        if tag.lower() in {"meta", "img", "input", "br", "hr", "link"}:
            self.elements.append(self._stack.pop())

    def handle_data(self, data: str) -> None:
        if not data.strip():
            return
        for item in self._stack:
            text_parts = item.get("text_parts")
            if isinstance(text_parts, list):
                text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index].get("tag") == lowered:
                while len(self._stack) > index:
                    self.elements.append(self._stack.pop())
                return

    def first_text(self, selector: str) -> str:
        for element in self.elements:
            if not self._matches_selector(element, selector):
                continue
            text_parts = element.get("text_parts")
            if not isinstance(text_parts, list):
                continue
            text = _compact_visible_text(" ".join(str(part) for part in text_parts))
            if text:
                return text
        return ""

    def first_attr(self, selector: str, attr_name: str) -> str:
        for element in self.elements:
            if not self._matches_selector(element, selector):
                continue
            attrs = element.get("attrs")
            if not isinstance(attrs, dict):
                continue
            value = attrs.get(attr_name.lower())
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _matches_selector(self, element: dict[str, object], selector: str) -> bool:
        parsed = _parse_simple_selector(selector)
        if parsed is None:
            return False
        tag, attr_name, attr_value, class_name, element_id = parsed
        element_tag = element.get("tag")
        attrs = element.get("attrs")
        if not isinstance(element_tag, str) or not isinstance(attrs, dict):
            return False
        if tag and element_tag != tag:
            return False
        if element_id and attrs.get("id") != element_id:
            return False
        if class_name:
            classes = str(attrs.get("class", "")).split()
            if class_name not in classes:
                return False
        if attr_name:
            value = attrs.get(attr_name)
            if attr_value is None:
                return value is not None
            return value == attr_value
        return True


def _parse_simple_selector(selector: str) -> tuple[str | None, str | None, str | None, str | None, str | None] | None:
    text = selector.strip().split()[0].strip() if isinstance(selector, str) and selector.strip() else ""
    if not text or "," in text:
        return None
    attr_name: str | None = None
    attr_value: str | None = None
    attr_match = re.search(r"\[([a-zA-Z0-9_-]+)(?:=['\"]?([^'\"\]]+)['\"]?)?\]", text)
    if attr_match:
        attr_name = attr_match.group(1).lower()
        attr_value = attr_match.group(2)
        text = text[: attr_match.start()] + text[attr_match.end() :]
    element_id: str | None = None
    id_match = re.search(r"#([a-zA-Z0-9_-]+)", text)
    if id_match:
        element_id = id_match.group(1)
        text = text.replace(f"#{element_id}", "", 1)
    class_name: str | None = None
    class_match = re.search(r"\.([a-zA-Z0-9_-]+)", text)
    if class_match:
        class_name = class_match.group(1)
        text = text.replace(f".{class_name}", "", 1)
    tag = text.lower() or None
    if tag is not None and not re.fullmatch(r"[a-z0-9_-]+", tag):
        return None
    return tag, attr_name, attr_value, class_name, element_id


def _compact_visible_text(decoded: str) -> str:
    without_scripts = re.sub(r"(?is)<(script|style|noscript|template)[^>]*>.*?</\1>", " ", decoded)
    without_tags = re.sub(r"(?s)<[^>]+>", " ", without_scripts)
    unescaped = html.unescape(without_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def _optional_non_negative_row_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _optional_row_ratio(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ratio = float(value)
    if ratio < 0 or ratio > 1:
        return None
    return ratio


def _digest_prefix(value: object, *, length: int = 16) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    if text.startswith("sha256:"):
        digest = text.removeprefix("sha256:")
        if len(digest) >= length and all(character in "0123456789abcdef" for character in digest[:length]):
            return f"sha256:{digest[:length]}"
    return None


def _required_payload_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        payload = value
    elif isinstance(value, bytearray):
        payload = bytes(value)
    else:
        raise ValueError("payload must be bytes")
    if not payload:
        raise ValueError("payload must not be empty")
    return payload


def _optional_capture_kind(value: object) -> str | None:
    if value in (None, ""):
        return None
    text = _required_text(value, field_name="source_capture_kind", max_length=16)
    if text not in {"get", "post", "browser"}:
        raise ValueError("source_capture_kind must be get, post, or browser")
    return text


def _optional_ratio(value: object, *, field_name: str) -> float | None:
    if value in (None, ""):
        return None
    return _ratio(value, field_name=field_name)


def _normalize_sha256_digest(value: str) -> str:
    digest = str(value).strip().lower().removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError("payload digest must be a sha256 hex digest")
    return f"sha256:{digest}"


def _optional_sha256_digest(value: object, *, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a sha256 digest")
    try:
        return _normalize_sha256_digest(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a sha256 digest") from exc


def _optional_low_cardinality_token(value: object, *, field_name: str, max_length: int) -> str | None:
    if value in (None, ""):
        return None
    text = _required_text(value, field_name=field_name, max_length=max_length)
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        raise ValueError(f"{field_name} must be a compact low-cardinality token")
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        raise ValueError(f"{field_name} must be a compact low-cardinality token")
    return text


def _normalize_payload_provenance(value: dict[str, Any] | None) -> dict[str, object] | None:
    if value is None:
        return None
    provenance = _required_dict(value, field_name="provenance")
    normalized: dict[str, object] = {}
    for key, item in provenance.items():
        key_text = str(key).strip().lower()
        if key_text in FORBIDDEN_PROVENANCE_KEYS:
            raise ValueError("provenance must not contain raw payload fields")
        if key_text in FIELD_EVIDENCE_PROVENANCE_KEYS:
            normalized[str(key)] = _minimized_field_evidence(item)
            continue
        if isinstance(item, str) and len(item) > 512:
            raise ValueError("provenance string values must be 512 characters or fewer")
        if isinstance(item, (dict, list)):
            _reject_nested_raw_provenance_keys(item)
            encoded = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
            if len(encoded.encode("utf-8")) > 2048:
                raise ValueError("provenance nested values must be compact")
        normalized[str(key)] = item
    return normalized


def _reject_nested_raw_provenance_keys(value: object) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in FORBIDDEN_PROVENANCE_KEYS:
                raise ValueError("provenance must not contain raw payload fields")
            _reject_nested_raw_provenance_keys(item)
    elif isinstance(value, list):
        for item in value:
            _reject_nested_raw_provenance_keys(item)


def _minimized_field_evidence(value: object) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    if isinstance(value, dict):
        for field_name, field_evidence in value.items():
            rows.append(_minimized_field_evidence_row(str(field_name), field_evidence))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, dict):
                field_name = str(item.get("field") or item.get("field_name") or item.get("name") or f"field_{index}")
                rows.append(_minimized_field_evidence_row(field_name, item))
            else:
                rows.append(_minimized_field_evidence_row(f"field_{index}", item))
    else:
        raise ValueError("provenance field evidence must be an object or array")
    if len(rows) > 50:
        raise ValueError("provenance field evidence must contain 50 fields or fewer")
    return {
        "profile": "generated-site-crawler-field-evidence-minimized-v1",
        "field_count": len(rows),
        "fields": rows,
        "raw_field_values_returned": False,
        "raw_text_returned": False,
    }


def _minimized_field_evidence_row(field_name: str, value: object) -> dict[str, object]:
    field_name_text = field_name.strip() or "unknown"
    row: dict[str, object] = {
        "field_name": _compact_field_name(field_name_text),
        "field_name_hash_prefix": hashlib.sha256(field_name_text.encode("utf-8")).hexdigest()[:16],
    }
    raw_value = value
    if isinstance(value, dict):
        source_value = value.get("source") or value.get("provenance") or value.get("evidence_source")
        confidence = value.get("confidence")
        raw_value = (
            value.get("value")
            if "value" in value
            else value.get("raw_value")
            if "raw_value" in value
            else value.get("text")
            if "text" in value
            else value.get("raw_text")
            if "raw_text" in value
            else value.get("html")
            if "html" in value
            else None
        )
        present = bool(value.get("present", raw_value not in (None, "")))
        row["present"] = present
        row["non_empty"] = bool(value.get("non_empty", raw_value not in (None, "", [], {})))
        if confidence is not None:
            row["confidence_bucket"] = _confidence_bucket(confidence)
        if source_value is not None:
            row["evidence_source_bucket"] = _compact_evidence_source(source_value)
    else:
        row["present"] = value is not None
        row["non_empty"] = value not in (None, "", [], {})
    row["value_length_bucket"] = _field_value_length_bucket(raw_value)
    if raw_value not in (None, ""):
        row["value_digest_prefix"] = hashlib.sha256(_field_value_bytes(raw_value)).hexdigest()[:16]
    row["raw_value_returned"] = False
    return row


def _compact_field_name(value: str) -> str:
    text = value.strip()
    if not text:
        return "unknown"
    if len(text) <= 64 and all(character.isalnum() or character in {"_", "-", "."} for character in text):
        return text
    return "field_name_hash_only"


def _compact_evidence_source(value: object) -> str:
    text = str(value).strip().lower()
    if not text:
        return "unknown"
    if len(text) <= 64 and all(character.isalnum() or character in {"_", "-", "."} for character in text):
        return text
    return "source_hash_only"


def _confidence_bucket(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unknown"
    confidence = float(value)
    if confidence >= 0.9:
        return "very_high"
    if confidence >= 0.75:
        return "high"
    if confidence >= 0.5:
        return "medium"
    if confidence >= 0:
        return "low"
    return "unknown"


def _field_value_length_bucket(value: object) -> str:
    if value in (None, ""):
        return "empty"
    length = len(_field_value_bytes(value))
    if length <= 32:
        return "le_32"
    if length <= 128:
        return "le_128"
    if length <= 512:
        return "le_512"
    if length <= 2048:
        return "le_2048"
    return "gt_2048"


def _field_value_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return str(value).encode("utf-8")


def _payload_idempotency_key(
    *,
    provided: str | None,
    crawler_id: int,
    generated_run_id: int,
    source_capture_kind: str | None,
    source_capture_id: int | None,
    payload_digest: str,
) -> str:
    if provided not in (None, ""):
        return _required_text(provided, field_name="idempotency_key", max_length=255)
    capture_part = (
        f"{source_capture_kind}-{source_capture_id}"
        if source_capture_kind is not None and source_capture_id is not None
        else "capture-none"
    )
    digest_part = payload_digest.removeprefix("sha256:")[:16]
    return f"generated-site-crawler:payload:crawler-{crawler_id}:run-{generated_run_id}:{capture_part}:{digest_part}"


def _payload_storage_decision(
    *,
    storage_policy: dict[str, object],
    payload_size_bytes: int,
    template_noise_ratio: float | None,
    storage_skip_decision: bool,
    storage_skip_reason: str | None,
) -> tuple[str, str]:
    max_payload_bytes = _required_positive_int(
        storage_policy.get("max_payload_bytes"),
        field_name="storage_policy.max_payload_bytes",
    )
    if payload_size_bytes > max_payload_bytes:
        return "rejected", "payload_size_exceeds_policy"
    max_template_noise_ratio = _ratio(
        storage_policy.get("max_template_noise_ratio"),
        field_name="storage_policy.max_template_noise_ratio",
    )
    if template_noise_ratio is not None and template_noise_ratio > max_template_noise_ratio:
        return "skipped", "template_noise_exceeds_policy"
    if storage_skip_decision:
        if storage_policy.get("storage_skip_decision_enabled") is not True:
            return "rejected", "storage_skip_not_enabled"
        return "skipped", storage_skip_reason or "storage_skip_requested"
    return "stored", "stored_single_primary_payload"


def _payload_schema_selector_rejection_reason(
    *,
    storage_policy: dict[str, object],
    crawler: GeneratedSiteCrawler,
    schema_version: str | None,
    selector_version: str | None,
) -> str | None:
    if storage_policy.get("schema_selector_enforcement_enabled") is not True:
        return None
    if storage_policy.get("enforce_schema_version") is True:
        expected_schema_version = _expected_schema_version(crawler)
        if expected_schema_version is None:
            return "schema_enforcement_missing_expected_version"
        if schema_version is None:
            return "schema_version_required_by_policy"
        if schema_version != expected_schema_version:
            return "schema_version_mismatch_by_policy"
    if storage_policy.get("enforce_selector_version") is True:
        expected_selector_version = _expected_selector_version(crawler)
        if expected_selector_version is None:
            return "selector_enforcement_missing_expected_version"
        if selector_version is None:
            return "selector_version_required_by_policy"
        if selector_version != expected_selector_version:
            return "selector_version_mismatch_by_policy"
    return None


def _generated_useful_payload_key(*, crawler_id: int, payload_digest: str, content_type: str) -> str:
    digest = payload_digest.removeprefix("sha256:")
    suffix = ".json" if "json" in content_type.lower() else ".txt" if content_type.startswith("text/") else ".bin"
    return f"generated-site-crawler-payloads/crawler-{crawler_id}/{digest[:2]}/{digest}{suffix}"


def _compact_payload_storage_policy(policy: dict[str, object]) -> dict[str, object]:
    return {
        "profile": SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE,
        "single_primary_payload": policy["single_primary_payload"],
        "primary_payload_pointer_field": policy["primary_payload_pointer_field"],
        "db_inline_primary_payload_allowed": policy["db_inline_primary_payload_allowed"],
        "payload_kind": policy["payload_kind"],
        "payload_storage_backend": policy["payload_storage_backend"],
        "payload_hash_algorithm": policy["payload_hash_algorithm"],
        "max_payload_bytes": policy["max_payload_bytes"],
        "max_template_noise_ratio": policy["max_template_noise_ratio"],
        "storage_skip_decision_enabled": bool(policy.get("storage_skip_decision_enabled", False)),
        "near_duplicate_skip_enabled": bool(policy.get("near_duplicate_skip_enabled", False)),
        "cross_crawler_exact_signature_skip_enabled": bool(
            policy.get("cross_crawler_exact_signature_skip_enabled", False)
        ),
        "minhash_lsh_index_enabled": bool(policy.get("minhash_lsh_index_enabled", False)),
        "minhash_permutation_count": policy.get("minhash_permutation_count"),
        "lsh_band_count": policy.get("lsh_band_count"),
        "similarity_storage_skip_enabled": bool(policy.get("similarity_storage_skip_enabled", False)),
        "cross_crawler_similarity_storage_skip_enabled": bool(
            policy.get("cross_crawler_similarity_storage_skip_enabled", False)
        ),
        "similarity_storage_skip_min_score": policy.get("similarity_storage_skip_min_score"),
        "similarity_storage_skip_candidate_limit": policy.get("similarity_storage_skip_candidate_limit"),
        "field_similarity_storage_skip_enabled": bool(policy.get("field_similarity_storage_skip_enabled", False)),
        "cross_crawler_field_similarity_storage_skip_enabled": bool(
            policy.get("cross_crawler_field_similarity_storage_skip_enabled", False)
        ),
        "field_similarity_storage_skip_min_shared_fields": policy.get(
            "field_similarity_storage_skip_min_shared_fields"
        ),
        "field_similarity_storage_skip_candidate_limit": policy.get("field_similarity_storage_skip_candidate_limit"),
        "schema_selector_enforcement_enabled": bool(policy.get("schema_selector_enforcement_enabled", False)),
        "enforce_schema_version": bool(policy.get("enforce_schema_version", False)),
        "enforce_selector_version": bool(policy.get("enforce_selector_version", False)),
    }


def _compact_schedule(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {
        "trigger": value.get("trigger"),
        "interval_hours": value.get("interval_hours"),
        "time_zone": value.get("time_zone"),
    }


def _compact_scope(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {
        "apex_domain": value.get("apex_domain"),
        "url_scope_present": bool(value.get("url_scope")),
        "allowed_path_prefix_count": _list_count(value.get("allowed_path_prefixes")),
    }


def _compact_topic_objective(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {
        "topic": value.get("topic"),
        "objective_present": bool(value.get("objective")),
    }


def _list_count(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def _datetime_iso(value: object) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _run_key_datetime_part(value: object) -> str:
    if not isinstance(value, datetime):
        return "none"
    normalized = value
    if normalized.tzinfo is None:
        normalized = normalized.replace(tzinfo=UTC)
    normalized = normalized.astimezone(UTC)
    return normalized.strftime("%Y%m%dT%H%M%SZ")


def _normalize_storage_policy(policy: dict[str, Any]) -> dict[str, object]:
    policy = _required_dict(policy, field_name="storage_policy")
    normalized = dict(policy)
    if normalized.get("single_primary_payload") is not True:
        raise ValueError("storage_policy.single_primary_payload must be true")
    if normalized.get("primary_payload_pointer_field") != "payload_storage_key":
        raise ValueError("storage_policy.primary_payload_pointer_field must be payload_storage_key")
    if normalized.get("db_inline_primary_payload_allowed") is not False:
        raise ValueError("storage_policy.db_inline_primary_payload_allowed must be false")
    payload_kind = _required_text(normalized.get("payload_kind"), field_name="storage_policy.payload_kind")
    if payload_kind not in ALLOWED_PAYLOAD_KINDS:
        raise ValueError(
            "storage_policy.payload_kind must be raw_response_body, compressed_text_payload, "
            "ai_useful_payload, or structured_useful_payload"
        )
    normalized["payload_kind"] = payload_kind
    normalized["max_payload_bytes"] = _required_positive_int(
        normalized.get("max_payload_bytes"),
        field_name="storage_policy.max_payload_bytes",
    )
    normalized["max_template_noise_ratio"] = _ratio(
        normalized.get("max_template_noise_ratio"),
        field_name="storage_policy.max_template_noise_ratio",
    )
    normalized["storage_skip_decision_enabled"] = bool(normalized.get("storage_skip_decision_enabled", False))
    normalized["near_duplicate_skip_enabled"] = bool(normalized.get("near_duplicate_skip_enabled", False))
    normalized["cross_crawler_exact_signature_skip_enabled"] = bool(
        normalized.get("cross_crawler_exact_signature_skip_enabled", False)
    )
    _normalize_minhash_lsh_storage_policy(normalized)
    _normalize_similarity_storage_skip_policy(normalized)
    _normalize_field_similarity_storage_skip_policy(normalized)
    _normalize_schema_selector_enforcement_policy(normalized)
    normalized["profile"] = SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE
    normalized.setdefault("payload_storage_backend", "artifact_storage")
    normalized.setdefault("payload_hash_algorithm", "sha256")
    return normalized


def _normalize_schema_selector_enforcement_policy(policy: dict[str, object]) -> None:
    enforce_schema = bool(policy.get("enforce_schema_version", False))
    enforce_selector = bool(policy.get("enforce_selector_version", False))
    enforcement_enabled = bool(
        policy.get("schema_selector_enforcement_enabled", False)
        or enforce_schema
        or enforce_selector
    )
    if enforcement_enabled and not enforce_schema and not enforce_selector:
        enforce_schema = True
        enforce_selector = True
    policy["schema_selector_enforcement_enabled"] = enforcement_enabled
    policy["enforce_schema_version"] = enforce_schema
    policy["enforce_selector_version"] = enforce_selector


def _normalize_minhash_lsh_storage_policy(policy: dict[str, object]) -> None:
    enabled = bool(policy.get("minhash_lsh_index_enabled", False))
    permutation_count = _required_positive_int(
        policy.get("minhash_permutation_count", DEFAULT_MINHASH_PERMUTATION_COUNT),
        field_name="storage_policy.minhash_permutation_count",
    )
    band_count = _required_positive_int(
        policy.get("lsh_band_count", DEFAULT_LSH_BAND_COUNT),
        field_name="storage_policy.lsh_band_count",
    )
    if permutation_count > 256:
        raise ValueError("storage_policy.minhash_permutation_count must be <= 256")
    if band_count > permutation_count:
        raise ValueError("storage_policy.lsh_band_count must be <= minhash_permutation_count")
    if permutation_count % band_count != 0:
        raise ValueError("storage_policy.minhash_permutation_count must be divisible by lsh_band_count")
    policy["minhash_lsh_index_enabled"] = enabled
    policy["minhash_permutation_count"] = permutation_count
    policy["lsh_band_count"] = band_count


def _normalize_similarity_storage_skip_policy(policy: dict[str, object]) -> None:
    enabled = bool(policy.get("similarity_storage_skip_enabled", False))
    cross_crawler_enabled = bool(policy.get("cross_crawler_similarity_storage_skip_enabled", False))
    min_score = _ratio(
        policy.get("similarity_storage_skip_min_score", 0.9),
        field_name="storage_policy.similarity_storage_skip_min_score",
    )
    candidate_limit = _required_positive_int(
        policy.get("similarity_storage_skip_candidate_limit", 20),
        field_name="storage_policy.similarity_storage_skip_candidate_limit",
    )
    if candidate_limit > 100:
        raise ValueError("storage_policy.similarity_storage_skip_candidate_limit must be <= 100")
    if enabled and policy.get("minhash_lsh_index_enabled") is not True:
        raise ValueError("storage_policy.similarity_storage_skip_enabled requires minhash_lsh_index_enabled")
    if cross_crawler_enabled and not enabled:
        raise ValueError(
            "storage_policy.cross_crawler_similarity_storage_skip_enabled requires similarity_storage_skip_enabled"
        )
    policy["similarity_storage_skip_enabled"] = enabled
    policy["cross_crawler_similarity_storage_skip_enabled"] = cross_crawler_enabled
    policy["similarity_storage_skip_min_score"] = min_score
    policy["similarity_storage_skip_candidate_limit"] = candidate_limit


def _normalize_field_similarity_storage_skip_policy(policy: dict[str, object]) -> None:
    enabled = bool(policy.get("field_similarity_storage_skip_enabled", False))
    cross_crawler_enabled = bool(policy.get("cross_crawler_field_similarity_storage_skip_enabled", False))
    min_shared_count = _bounded_min_shared_field_digest_count(
        policy.get("field_similarity_storage_skip_min_shared_fields", 2)
    )
    candidate_limit = _required_positive_int(
        policy.get("field_similarity_storage_skip_candidate_limit", 20),
        field_name="storage_policy.field_similarity_storage_skip_candidate_limit",
    )
    if candidate_limit > 100:
        raise ValueError("storage_policy.field_similarity_storage_skip_candidate_limit must be <= 100")
    if cross_crawler_enabled and not enabled:
        raise ValueError(
            "storage_policy.cross_crawler_field_similarity_storage_skip_enabled requires "
            "field_similarity_storage_skip_enabled"
        )
    policy["field_similarity_storage_skip_enabled"] = enabled
    policy["cross_crawler_field_similarity_storage_skip_enabled"] = cross_crawler_enabled
    policy["field_similarity_storage_skip_min_shared_fields"] = min_shared_count
    policy["field_similarity_storage_skip_candidate_limit"] = candidate_limit


def _normalize_scope(scope: dict[str, Any]) -> dict[str, object]:
    normalized = _required_dict(scope, field_name="scope")
    if not normalized.get("apex_domain") and not normalized.get("url_scope"):
        raise ValueError("scope must include apex_domain or url_scope")
    return normalized


def _normalize_topic_objective(topic_objective: dict[str, Any]) -> dict[str, object]:
    normalized = _required_dict(topic_objective, field_name="topic_objective")
    if not normalized.get("topic") and not normalized.get("objective"):
        raise ValueError("topic_objective must include topic or objective")
    return normalized


def _normalize_schedule(schedule: dict[str, Any]) -> dict[str, object]:
    normalized = _required_dict(schedule, field_name="schedule")
    interval_hours = normalized.get("interval_hours")
    if interval_hours is not None:
        normalized["interval_hours"] = _required_positive_int(interval_hours, field_name="schedule.interval_hours")
    if not normalized.get("trigger") and "interval_hours" not in normalized:
        raise ValueError("schedule must include trigger or interval_hours")
    return normalized


def _normalize_quality_slo(quality_slo: dict[str, Any]) -> dict[str, object]:
    normalized = _required_dict(quality_slo, field_name="quality_slo")
    if "min_saved_information_hit_rate" in normalized:
        normalized["min_saved_information_hit_rate"] = _ratio(
            normalized.get("min_saved_information_hit_rate"),
            field_name="quality_slo.min_saved_information_hit_rate",
        )
    if "max_template_noise_ratio" in normalized:
        normalized["max_template_noise_ratio"] = _ratio(
            normalized.get("max_template_noise_ratio"),
            field_name="quality_slo.max_template_noise_ratio",
        )
    return normalized


def _normalize_seed_urls(seed_urls: list[Any] | None) -> list[str] | None:
    if seed_urls is None:
        return None
    if not isinstance(seed_urls, list):
        raise ValueError("seed_urls must be a list")
    if len(seed_urls) > 50:
        raise ValueError("seed_urls must contain 50 items or fewer")
    normalized: list[str] = []
    for item in seed_urls:
        if not isinstance(item, str):
            raise ValueError("seed_urls must contain strings")
        value = item.strip()
        if value:
            normalized.append(value)
    return normalized or None


def _normalize_optional_dict(value: dict[str, Any] | None, *, field_name: str) -> dict[str, object] | None:
    if value is None:
        return None
    return _required_dict(value, field_name=field_name)


def _required_dict(value: object, *, field_name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an object")
    if len(value) > 50:
        raise ValueError(f"{field_name} must contain 50 fields or fewer")
    return dict(value)


def _normalize_crawler_key(value: str) -> str:
    text = _required_text(value, field_name="crawler_key", max_length=255)
    if not all(character.isalnum() or character in {"_", ".", "-", ":"} for character in text):
        raise ValueError("crawler_key must contain only letters, numbers, dot, dash, colon, or underscore")
    return text.lower()


def _normalize_choice(value: object, *, field_name: str, allowed: set[str]) -> str:
    text = _required_text(value, field_name=field_name, max_length=64)
    if text not in allowed:
        allowed_values = ", ".join(sorted(allowed))
        raise ValueError(f"{field_name} must be one of: {allowed_values}")
    return text


def _required_text(value: object, *, field_name: str, max_length: int = 120) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} is required")
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} is required")
    if len(text) > max_length:
        raise ValueError(f"{field_name} must be {max_length} characters or fewer")
    return text


def _required_worker_id(value: object) -> str:
    return _required_text(value, field_name="worker_id", max_length=120)


def _optional_text(value: object, *, field_name: str, max_length: int) -> str | None:
    if value in (None, ""):
        return None
    return _required_text(value, field_name=field_name, max_length=max_length)


def _required_positive_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a positive integer")
    if value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _optional_positive_int(value: object, *, field_name: str) -> int | None:
    if value in (None, ""):
        return None
    return _required_positive_int(value, field_name=field_name)


def _non_negative_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _ratio(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a number between 0 and 1")
    result = float(value)
    if result < 0 or result > 1:
        raise ValueError(f"{field_name} must be a number between 0 and 1")
    return result


def _bounded_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be between 1 and 100")
    if value < 1 or value > 100:
        raise ValueError("limit must be between 1 and 100")
    return value


def _bounded_selector_candidate_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("max_candidate_selectors must be between 1 and 20")
    if value < 1 or value > 20:
        raise ValueError("max_candidate_selectors must be between 1 and 20")
    return value


def _bounded_visibility_timeout_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("visibility_timeout_seconds must be an integer")
    if value < 1 or value > 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    return value


def _bounded_worker_lease_duration_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("lease_duration_seconds must be between 1 and 3600")
    if value < 1 or value > 3600:
        raise ValueError("lease_duration_seconds must be between 1 and 3600")
    return value


def _bounded_worker_lease_heartbeat_interval_seconds(
    value: object,
    *,
    lease_duration_seconds: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("heartbeat_interval_seconds must be between 1 and 3600")
    if value < 1 or value > 3600:
        raise ValueError("heartbeat_interval_seconds must be between 1 and 3600")
    if value > lease_duration_seconds:
        raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")
    return value


def _bounded_worker_lease_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be between 1 and 1000")
    if value < 1 or value > 1000:
        raise ValueError("limit must be between 1 and 1000")
    return value
