from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedSiteCrawler, GeneratedSiteCrawlerPayload
from webarchiver.storage.factory import build_artifact_storage


GENERATED_SITE_CRAWLER_REGISTRY_PROFILE = "generated-site-crawler-registry-v1"
GENERATED_SITE_CRAWLER_DUE_CRAWLER_PROFILE = "generated-site-crawler-due-crawler-preview-v1"
GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCEMENT_PROFILE = (
    "generated-site-crawler-schedule-cursor-advancement-v1"
)
GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_PROFILE = "generated-site-crawler-schedule-worker-tick-v1"
GENERATED_SITE_CRAWLER_PAYLOAD_WRITER_PROFILE = "generated-site-crawler-useful-payload-writer-v1"
SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE = "generated-site-crawler-single-payload-storage-contract-v1"
CONTENT_SIGNATURE_ALGORITHM = "normalized-payload-sha256-v1"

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


    def list_due_schedule_crawlers(
        self,
        db: Session,
        *,
        limit: int = 20,
        now: datetime | None = None,
    ) -> dict[str, object]:
        due_limit = _bounded_limit(limit)
        current_time = now or datetime.now(UTC)
        due_rows = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.status == "active")
            .filter(GeneratedSiteCrawler.schedule_status == "active")
            .filter(GeneratedSiteCrawler.review_status == "approved")
            .filter(GeneratedSiteCrawler.next_due_at.isnot(None))
            .filter(GeneratedSiteCrawler.next_due_at <= current_time)
            .order_by(GeneratedSiteCrawler.next_due_at.asc(), GeneratedSiteCrawler.id.asc())
            .limit(due_limit + 1)
            .all()
        )
        due_crawlers = due_rows[:due_limit]
        candidate_status_counts: dict[str, int] = {}
        candidate_summaries: list[dict[str, object]] = []
        blocked_crawler_count = 0
        ready_crawler_count = 0

        for crawler in due_crawlers:
            _required_positive_int(getattr(crawler, "id", None), field_name="crawler_id")
            blockers = _site_crawler_schedule_blockers(crawler)
            if blockers:
                candidate_status = "blocked"
                blocked_crawler_count += 1
            else:
                candidate_status = "ready"
                ready_crawler_count += 1
            candidate_status_counts[candidate_status] = candidate_status_counts.get(candidate_status, 0) + 1
            candidate_summaries.append(
                _serialize_site_crawler_schedule_candidate(
                    crawler=crawler,
                    candidate_status=candidate_status,
                    blockers=blockers,
                )
            )

        return {
            "profile": GENERATED_SITE_CRAWLER_DUE_CRAWLER_PROFILE,
            "source": "generated_site_crawlers",
            "due_limit": due_limit,
            "due_crawler_count": len(due_crawlers),
            "due_crawler_truncated": len(due_rows) > due_limit,
            "ready_crawler_count": ready_crawler_count,
            "blocked_crawler_count": blocked_crawler_count,
            "candidate_status_counts": dict(sorted(candidate_status_counts.items())),
            "schedule_selection_policy": {
                "profile": "generated-site-crawler-direct-schedule-selection-policy-v1",
                "due_selection": "active_approved_active_schedule_next_due_at_lte_now",
                "requires_latest_generated_run": True,
                "creates_automation_requests": False,
                "launches_crawlers": False,
                "advances_next_due_at": False,
            },
            "crawlers": candidate_summaries,
            "limitations": [
                "direct_due_window_preview_only",
                "bounded_due_scan",
                "not_durable_queue",
                "not_crawler_execution",
                "not_cursor_advancement",
                "not_next_due_calculation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_script_source_not_returned",
            ],
        }

    def schedule_worker_tick(
        self,
        db: Session,
        *,
        now: datetime | None = None,
    ) -> dict[str, object]:
        tick_at = _normalize_datetime(now or datetime.now(UTC))

        query = (
            db.query(GeneratedSiteCrawler)
            .filter(GeneratedSiteCrawler.status == "active")
            .filter(GeneratedSiteCrawler.schedule_status == "active")
            .filter(GeneratedSiteCrawler.review_status == "approved")
            .filter(GeneratedSiteCrawler.next_due_at.isnot(None))
            .filter(GeneratedSiteCrawler.next_due_at <= tick_at)
            .order_by(
                GeneratedSiteCrawler.next_due_at.asc(),
                GeneratedSiteCrawler.id.asc(),
            )
        )
        with_for_update = getattr(query, "with_for_update", None)
        if callable(with_for_update):
            try:
                query = with_for_update(skip_locked=True)
            except TypeError:
                query = with_for_update()
        rows = query.limit(1).all()
        crawler = rows[0] if rows else None
        if crawler is None:
            return _schedule_worker_tick_response(
                crawler=None,
                tick_result="no_due_site_crawler",
                claimed_at=tick_at,
                blockers=[],
            )

        blockers = _site_crawler_schedule_worker_blockers(crawler=crawler, now=tick_at)

        return _schedule_worker_tick_response(
            crawler=crawler,
            tick_result="selected",
            claimed_at=tick_at,
            blockers=blockers,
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
            storage = build_artifact_storage()
            try:
                stored = storage.put_bytes(
                    storage_key,
                    payload_bytes,
                    db=db,
                    content_type=normalized_content_type,
                )
            except TypeError:
                stored = storage.put_bytes(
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
        )

    def advance_schedule_cursor(
        self,
        db: Session,
        *,
        crawler_id: int,
        completion_status: str,
        completed_at: datetime | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_crawler_id = _required_positive_int(crawler_id, field_name="crawler_id")
        advanced_at = _normalize_datetime(now or datetime.now(UTC))
        terminal_status = _schedule_completion_status(completion_status)
        terminal_at = _normalize_datetime(completed_at or advanced_at)
        crawler_query = db.query(GeneratedSiteCrawler).filter(GeneratedSiteCrawler.id == normalized_crawler_id)
        with_for_update = getattr(crawler_query, "with_for_update", None)
        if callable(with_for_update):
            crawler_query = with_for_update()
        crawler = crawler_query.one_or_none()
        if crawler is None:
            raise LookupError("generated site crawler not found")

        previous_next_due_at = getattr(crawler, "next_due_at", None)
        previous_next_due_at = _normalize_datetime(previous_next_due_at) if previous_next_due_at is not None else None
        blockers = _schedule_cursor_advancement_blockers(
            crawler=crawler,
            completion_status=terminal_status,
            previous_next_due_at=previous_next_due_at,
        )
        if blockers:
            return _schedule_cursor_advancement_response(
                crawler=crawler,
                advancement_status="blocked",
                advanced_at=advanced_at,
                completion_status=terminal_status,
                previous_next_due_at=previous_next_due_at,
                next_due_at=getattr(crawler, "next_due_at", None),
                blockers=blockers,
                cursor_policy=_schedule_cursor_policy(getattr(crawler, "schedule_json", None), terminal_status),
            )

        assert previous_next_due_at is not None
        cursor_watermark_at = max(terminal_at, advanced_at)
        next_due_at = _next_due_at_for_schedule(
            schedule=getattr(crawler, "schedule_json", None),
            previous_due_at=previous_next_due_at,
            completed_at=terminal_at,
            cursor_watermark_at=cursor_watermark_at,
            completion_status=terminal_status,
        )
        crawler.last_scheduled_at = previous_next_due_at
        if terminal_status == "completed":
            crawler.last_success_at = terminal_at
        else:
            crawler.last_failure_at = terminal_at
        crawler.next_due_at = next_due_at
        commit = getattr(db, "commit", None)
        if callable(commit):
            commit()
        refresh = getattr(db, "refresh", None)
        if callable(refresh):
            refresh(crawler)
        return _schedule_cursor_advancement_response(
            crawler=crawler,
            advancement_status="advanced",
            advanced_at=advanced_at,
            completion_status=terminal_status,
            previous_next_due_at=previous_next_due_at,
            next_due_at=next_due_at,
            blockers=[],
            cursor_policy=_schedule_cursor_policy(getattr(crawler, "schedule_json", None), terminal_status),
        )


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
            "not_payload_schema_migration",
            "not_near_duplicate_index_runtime",
            "not_crawler_executor",
        ],
    }
    return payload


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


def _serialize_site_crawler_schedule_candidate(
    *,
    crawler: GeneratedSiteCrawler,
    candidate_status: str,
    blockers: list[str],
) -> dict[str, object]:
    return {
        "crawler_id": _required_positive_int(getattr(crawler, "id", None), field_name="crawler_id"),
        "crawler_key": getattr(crawler, "crawler_key", None),
        "script_id": _required_positive_int(getattr(crawler, "script_id", None), field_name="script_id"),
        "latest_run_id": _optional_positive_int(getattr(crawler, "latest_run_id", None), field_name="latest_run_id"),
        "run_key": _site_crawler_schedule_run_key(crawler),
        "candidate_status": candidate_status,
        "deployment_status": getattr(crawler, "deployment_status", None),
        "next_due_at": _datetime_iso(getattr(crawler, "next_due_at", None)),
        "blockers": blockers,
    }


def _site_crawler_schedule_plan_json(
    *,
    crawler: GeneratedSiteCrawler,
    run_key: str,
    selected_at: datetime,
) -> dict[str, object]:
    return {
        "profile": "generated-site-crawler-direct-schedule-plan-v1",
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
        "selected_at": selected_at.isoformat(),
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
            "direct_plan_only",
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
        "source": "generated_site_crawlers",
        "completion_status": completion_status,
        "advancement_status": advancement_status,
        "advanced_at": advanced_at.isoformat(),
        "site_crawler_id": getattr(crawler, "id", None) if crawler is not None else None,
        "crawler_key": getattr(crawler, "crawler_key", None) if crawler is not None else None,
        "script_id": getattr(crawler, "script_id", None) if crawler is not None else None,
        "latest_run_id": getattr(crawler, "latest_run_id", None) if crawler is not None else None,
        "previous_next_due_at": _datetime_iso(previous_next_due_at),
        "next_due_at": _datetime_iso(next_due_at),
        "last_scheduled_at": _datetime_iso(getattr(crawler, "last_scheduled_at", None)) if crawler is not None else None,
        "last_success_at": _datetime_iso(getattr(crawler, "last_success_at", None)) if crawler is not None else None,
        "last_failure_at": _datetime_iso(getattr(crawler, "last_failure_at", None)) if crawler is not None else None,
        "cursor_policy": cursor_policy,
        "blockers": blockers,
        "limitations": [
            "direct_cursor_advancement",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _schedule_worker_tick_response(
    *,
    crawler: GeneratedSiteCrawler | None,
    tick_result: str,
    claimed_at: datetime,
    blockers: list[str],
) -> dict[str, object]:
    run_key = _site_crawler_schedule_run_key(crawler) if crawler is not None else None
    return {
        "profile": GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_TICK_PROFILE,
        "source": "generated_site_crawlers",
        "tick_result": tick_result,
        "plan_status": "blocked" if blockers else ("ready" if crawler is not None else "idle"),
        "selected_at": claimed_at.isoformat(),
        "crawler": (
            _serialize_site_crawler_schedule_candidate(
                crawler=crawler,
                candidate_status="blocked" if blockers else "ready",
                blockers=blockers,
            )
            if crawler is not None
            else None
        ),
        "execution_plan": (
            _schedule_worker_execution_plan(
                crawler=crawler,
                run_key=run_key,
                selected_at=claimed_at,
                blockers=blockers,
            )
            if crawler is not None
            else None
        ),
        "blockers": blockers,
        "execution_policy": {
            "durable_queue": False,
            "launch_crawler": False,
            "advances_cursor": False,
            "writes_payload": False,
        },
        "operator_next_steps": (
            [
                "write_useful_payloads_with_site_crawler_payload_writer_endpoint",
                "advance_schedule_cursor_for_crawler_after_terminal_completion",
            ]
            if crawler is not None and not blockers
            else []
        ),
        "limitations": [
            "direct_due_crawler_selection_only",
            "not_crawler_execution",
            "not_payload_writer",
            "not_cursor_advancement",
            "not_auto_script_promotion",
            "no_durable_schedule_queue",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }


def _schedule_worker_execution_plan(
    *,
    crawler: GeneratedSiteCrawler,
    run_key: str | None,
    selected_at: datetime,
    blockers: list[str],
) -> dict[str, object]:
    storage_contract = _safe_storage_contract_summary(getattr(crawler, "storage_policy_json", None))
    return {
        "profile": "generated-site-crawler-schedule-execution-plan-v1",
        "plan_status": "blocked" if blockers else "ready",
        "run_key": run_key,
        "site_crawler_id": getattr(crawler, "id", None),
        "crawler_key": getattr(crawler, "crawler_key", None),
        "script_id": getattr(crawler, "script_id", None),
        "latest_run_id": getattr(crawler, "latest_run_id", None),
        "route_package_id": getattr(crawler, "route_package_id", None),
        "selected_at": selected_at.isoformat(),
        "due_window": {
            "crawler_next_due_at": _datetime_iso(getattr(crawler, "next_due_at", None)),
        },
        "schedule": _compact_schedule(getattr(crawler, "schedule_json", None)),
        "scope": _compact_scope(getattr(crawler, "scope_json", None)),
        "topic_objective": _compact_topic_objective(getattr(crawler, "topic_objective_json", None)),
        "seed_url_count": _list_count(getattr(crawler, "seed_urls_json", None)),
        "storage_contract": storage_contract,
        "expected_outputs": {
            "useful_payload_writer_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/payloads",
            "cursor_advancement_endpoint": "/api/generated-scripts/site-crawlers/{crawler_id}/advance-schedule-cursor",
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


def _site_crawler_schedule_worker_blockers(
    *,
    crawler: GeneratedSiteCrawler,
    now: datetime,
) -> list[str]:
    blockers: list[str] = []
    if getattr(crawler, "status", None) != "active":
        blockers.append("site_crawler_not_active")
    if getattr(crawler, "schedule_status", None) != "active":
        blockers.append("site_crawler_schedule_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("site_crawler_not_approved")
    if not _has_complete_single_payload_storage_contract(getattr(crawler, "storage_policy_json", None)):
        blockers.append("missing_single_payload_storage_contract")
    crawler_latest_run_id = _optional_int_or_none(getattr(crawler, "latest_run_id", None))
    if crawler_latest_run_id is None:
        blockers.append("missing_latest_generated_run")
    next_due_at = getattr(crawler, "next_due_at", None)
    if next_due_at is None:
        blockers.append("missing_next_due_at")
    elif _normalize_datetime(next_due_at) > now:
        blockers.append("site_crawler_not_due")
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


def _schedule_cursor_advancement_blockers(
    *,
    crawler: GeneratedSiteCrawler,
    completion_status: str | None,
    previous_next_due_at: datetime | None,
) -> list[str]:
    blockers: list[str] = []
    if completion_status not in {"completed", "failed"}:
        blockers.append("missing_completion_status")
    if previous_next_due_at is None:
        blockers.append("missing_next_due_at")
    if getattr(crawler, "status", None) != "active":
        blockers.append("site_crawler_not_active")
    if getattr(crawler, "schedule_status", None) != "active":
        blockers.append("site_crawler_schedule_not_active")
    if getattr(crawler, "review_status", None) != "approved":
        blockers.append("site_crawler_not_approved")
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
        "requires_terminal_status": True,
        "launches_crawler": False,
    }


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
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _schedule_completion_status(value: object) -> str:
    text = _required_text(value, field_name="completion_status", max_length=32)
    if text not in {"completed", "failed"}:
        raise ValueError("completion_status must be completed or failed")
    return text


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


def _plain_hash_prefix(value: object, *, length: int = 16) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if len(text) < length:
        return None
    if all(character in "0123456789abcdef" for character in text[:length]):
        return text[:length]
    return None


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _optional_non_negative_row_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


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
    if policy.get("single_primary_payload") is not True:
        raise ValueError("storage_policy.single_primary_payload must be true")
    if policy.get("primary_payload_pointer_field") != "payload_storage_key":
        raise ValueError("storage_policy.primary_payload_pointer_field must be payload_storage_key")
    if policy.get("db_inline_primary_payload_allowed") is not False:
        raise ValueError("storage_policy.db_inline_primary_payload_allowed must be false")
    payload_kind = _required_text(policy.get("payload_kind"), field_name="storage_policy.payload_kind")
    if payload_kind not in ALLOWED_PAYLOAD_KINDS:
        raise ValueError(
            "storage_policy.payload_kind must be raw_response_body, compressed_text_payload, "
            "ai_useful_payload, or structured_useful_payload"
        )
    payload_storage_backend = _required_text(
        policy.get("payload_storage_backend", "artifact_storage"),
        field_name="storage_policy.payload_storage_backend",
        max_length=64,
    )
    if payload_storage_backend != "artifact_storage":
        raise ValueError("storage_policy.payload_storage_backend must be artifact_storage")
    payload_hash_algorithm = _required_text(
        policy.get("payload_hash_algorithm", "sha256"),
        field_name="storage_policy.payload_hash_algorithm",
        max_length=32,
    )
    if payload_hash_algorithm != "sha256":
        raise ValueError("storage_policy.payload_hash_algorithm must be sha256")
    normalized: dict[str, object] = {
        "single_primary_payload": True,
        "primary_payload_pointer_field": "payload_storage_key",
        "db_inline_primary_payload_allowed": False,
        "payload_kind": payload_kind,
        "payload_storage_backend": payload_storage_backend,
        "payload_hash_algorithm": payload_hash_algorithm,
        "max_payload_bytes": _required_positive_int(
            policy.get("max_payload_bytes"),
            field_name="storage_policy.max_payload_bytes",
        ),
        "max_template_noise_ratio": _ratio(
            policy.get("max_template_noise_ratio"),
            field_name="storage_policy.max_template_noise_ratio",
        ),
        "storage_skip_decision_enabled": bool(policy.get("storage_skip_decision_enabled", False)),
        "near_duplicate_skip_enabled": bool(policy.get("near_duplicate_skip_enabled", False)),
        "cross_crawler_exact_signature_skip_enabled": bool(
            policy.get("cross_crawler_exact_signature_skip_enabled", False)
        ),
    }
    compression = _optional_text(policy.get("compression"), field_name="storage_policy.compression", max_length=32)
    if compression is not None:
        normalized["compression"] = compression
    normalized["field_similarity_storage_skip_enabled"] = bool(
        policy.get("field_similarity_storage_skip_enabled", False)
    )
    normalized["cross_crawler_field_similarity_storage_skip_enabled"] = bool(
        policy.get("cross_crawler_field_similarity_storage_skip_enabled", False)
    )
    normalized["field_similarity_storage_skip_min_shared_fields"] = _bounded_min_shared_field_digest_count(
        policy.get("field_similarity_storage_skip_min_shared_fields", 2)
    )
    normalized["field_similarity_storage_skip_candidate_limit"] = _required_positive_int(
        policy.get("field_similarity_storage_skip_candidate_limit", 20),
        field_name="storage_policy.field_similarity_storage_skip_candidate_limit",
    )
    normalized["schema_selector_enforcement_enabled"] = bool(
        policy.get("schema_selector_enforcement_enabled", False)
    )
    normalized["enforce_schema_version"] = bool(policy.get("enforce_schema_version", False))
    normalized["enforce_selector_version"] = bool(policy.get("enforce_selector_version", False))
    if normalized["field_similarity_storage_skip_candidate_limit"] > 100:
        raise ValueError("storage_policy.field_similarity_storage_skip_candidate_limit must be <= 100")
    if (
        normalized["cross_crawler_field_similarity_storage_skip_enabled"] is True
        and normalized["field_similarity_storage_skip_enabled"] is not True
    ):
        raise ValueError(
            "storage_policy.cross_crawler_field_similarity_storage_skip_enabled requires "
            "field_similarity_storage_skip_enabled"
        )
    _normalize_field_similarity_storage_skip_policy(normalized)
    _normalize_schema_selector_enforcement_policy(normalized)
    normalized["profile"] = SINGLE_PAYLOAD_STORAGE_CONTRACT_PROFILE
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
