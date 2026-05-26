from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import search_service
from webarchiver.search.indexing import (
    acquire_search_index_worker_lease,
    claim_next_search_index_worker_fleet_target,
    claim_next_search_index_work_item,
    complete_search_index_worker_fleet_target,
    enqueue_missing_capture_search_index_work_items,
    expire_stale_search_index_worker_leases,
    heartbeat_search_index_work_item,
    process_claimed_search_index_work_item,
    reclaim_expired_search_index_worker_fleet_targets,
    reclaim_expired_search_index_work_items,
    release_search_index_worker_lease,
    renew_search_index_work_item_claim,
    renew_search_index_worker_lease,
    record_search_index_work_item_worker_fleet_recommendation,
    record_search_index_worker_fleet_target,
    search_index_worker_fleet_recommendation_profile,
    search_index_worker_fleet_target_profile,
    search_index_alert_notification_queue_profile,
    search_index_worker_lease_liveness_profile,
    search_index_work_item_prometheus_alert_rules,
    search_index_work_item_prometheus_metrics,
    search_index_work_item_liveness_alert_profile,
    search_index_work_item_liveness_profile,
    search_index_work_item_runbook_profile,
    search_index_work_item_slo_profile,
    search_index_work_item_worker_fleet_profile,
    search_index_work_queue_alert_profile,
    search_index_work_queue_lag_profile,
    search_inverted_index_capacity_plan,
    search_query_fanout_capacity_plan,
    search_routing_partition_capacity_plan,
    search_segment_merge_capacity_plan,
)
from webarchiver.search.query import SearchFilters

router = APIRouter(prefix="/api/search", tags=["search"])
service = search_service

_ROUTE_FILTER_FIELDS = (
    "capture_kind",
    "url_contains",
    "url_id",
    "script_version",
    "language",
    "readability_status",
    "max_template_noise_ratio",
    "min_readability_score",
)


@router.get("/index-capacity-plan")
def index_capacity_plan(
    expected_document_count: int = 1_000_000_000,
    average_unique_terms_per_document: int = 300,
    expected_unique_term_count: int = 100_000_000,
    average_posting_bytes: int = 12,
    average_term_dictionary_bytes: int = 64,
    average_stored_preview_bytes: int = 2048,
    average_doc_values_bytes: int = 128,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return search_inverted_index_capacity_plan(
            expected_document_count=expected_document_count,
            average_unique_terms_per_document=average_unique_terms_per_document,
            expected_unique_term_count=expected_unique_term_count,
            average_posting_bytes=average_posting_bytes,
            average_term_dictionary_bytes=average_term_dictionary_bytes,
            average_stored_preview_bytes=average_stored_preview_bytes,
            average_doc_values_bytes=average_doc_values_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/segment-merge-plan")
def search_segment_merge_plan(
    expected_document_count: int = 1_000_000_000,
    flush_segment_document_count: int = 100_000,
    max_merged_segment_document_count: int = 10_000_000,
    merge_factor: int = 10,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return search_segment_merge_capacity_plan(
            expected_document_count=expected_document_count,
            flush_segment_document_count=flush_segment_document_count,
            max_merged_segment_document_count=max_merged_segment_document_count,
            merge_factor=merge_factor,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/query-fanout-plan")
def search_query_fanout_plan(
    shard_count: int = 1024,
    searched_shard_count: int = 1024,
    requested_top_k: int = 20,
    per_shard_candidate_multiplier: int = 4,
    average_candidate_bytes: int = 96,
    average_query_terms: int = 4,
    average_postings_per_term_per_shard: int = 50_000,
) -> dict[str, object]:
    try:
        return search_query_fanout_capacity_plan(
            shard_count=shard_count,
            searched_shard_count=searched_shard_count,
            requested_top_k=requested_top_k,
            per_shard_candidate_multiplier=per_shard_candidate_multiplier,
            average_candidate_bytes=average_candidate_bytes,
            average_query_terms=average_query_terms,
            average_postings_per_term_per_shard=average_postings_per_term_per_shard,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/routing-partition-plan")
def search_routing_partition_plan(
    shard_count: int = 1024,
    topic_partition_count: int = 256,
    selected_topic_partition_count: int = 16,
    time_partition_count: int = 365,
    selected_time_partition_count: int = 30,
    language_partition_count: int = 32,
    selected_language_partition_count: int = 4,
    average_shards_per_partition: int = 4,
) -> dict[str, object]:
    try:
        return search_routing_partition_capacity_plan(
            shard_count=shard_count,
            topic_partition_count=topic_partition_count,
            selected_topic_partition_count=selected_topic_partition_count,
            time_partition_count=time_partition_count,
            selected_time_partition_count=selected_time_partition_count,
            language_partition_count=language_partition_count,
            selected_language_partition_count=selected_language_partition_count,
            average_shards_per_partition=average_shards_per_partition,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-queue-lag-profile")
def search_work_queue_lag_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_queue_lag_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-queue-alert-profile")
def search_work_queue_alert_profile(
    limit: int = 100,
    pending_due_warning_threshold: int = 1,
    pending_due_critical_threshold: int = 100,
    oldest_due_age_warning_seconds: int = 300,
    oldest_due_age_critical_seconds: int = 1800,
    retry_pending_warning_threshold: int = 1,
    retry_pending_critical_threshold: int = 100,
    claimed_expired_warning_threshold: int = 1,
    claimed_expired_critical_threshold: int = 10,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_queue_alert_profile(
            db,
            limit=limit,
            pending_due_warning_threshold=pending_due_warning_threshold,
            pending_due_critical_threshold=pending_due_critical_threshold,
            oldest_due_age_warning_seconds=oldest_due_age_warning_seconds,
            oldest_due_age_critical_seconds=oldest_due_age_critical_seconds,
            retry_pending_warning_threshold=retry_pending_warning_threshold,
            retry_pending_critical_threshold=retry_pending_critical_threshold,
            claimed_expired_warning_threshold=claimed_expired_warning_threshold,
            claimed_expired_critical_threshold=claimed_expired_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-liveness-profile")
def search_work_item_liveness_profile(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_item_liveness_profile(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-lease-acquire")
def search_worker_lease_acquire(
    worker_id: str,
    worker_group: str = "default",
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = acquire_search_index_worker_lease(
            db,
            worker_id=worker_id,
            worker_group=worker_group,
            lease_duration_seconds=lease_duration_seconds,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/worker-lease-renew")
def search_worker_lease_renew(
    worker_id: str,
    lease_generation: int,
    worker_group: str = "default",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = renew_search_index_worker_lease(
            db,
            worker_id=worker_id,
            worker_group=worker_group,
            lease_generation=lease_generation,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/worker-lease-release")
def search_worker_lease_release(
    worker_id: str,
    lease_generation: int,
    worker_group: str = "default",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = release_search_index_worker_lease(
            db,
            worker_id=worker_id,
            worker_group=worker_group,
            lease_generation=lease_generation,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/worker-lease-expire-stale")
def search_worker_lease_expire_stale(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = expire_stale_search_index_worker_leases(
            db,
            limit=limit,
            worker_group=worker_group,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/worker-lease-liveness-profile")
def search_worker_lease_liveness_profile(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_worker_lease_liveness_profile(
            db,
            limit=limit,
            worker_group=worker_group,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-worker-fleet-profile")
def search_work_item_worker_fleet_profile(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    target_ready_backlog_per_worker: int = 50,
    max_recommended_worker_count: int = 1000,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_item_worker_fleet_profile(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
            target_ready_backlog_per_worker=target_ready_backlog_per_worker,
            max_recommended_worker_count=max_recommended_worker_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/work-item-worker-fleet-recommendation-record")
def search_work_item_worker_fleet_recommendation_record(
    worker_group: str = "default",
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    target_ready_backlog_per_worker: int = 50,
    max_recommended_worker_count: int = 1000,
    force_record: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = record_search_index_work_item_worker_fleet_recommendation(
            db,
            worker_group=worker_group,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
            target_ready_backlog_per_worker=target_ready_backlog_per_worker,
            max_recommended_worker_count=max_recommended_worker_count,
            force_record=force_record,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/work-item-worker-fleet-recommendation-profile")
def search_work_item_worker_fleet_recommendation_profile(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_worker_fleet_recommendation_profile(
            db,
            limit=limit,
            worker_group=worker_group,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-fleet-target-record")
def search_worker_fleet_target_record(
    worker_group: str = "default",
    recommendation_limit: int = 100,
    current_worker_count: int | None = None,
    min_worker_count: int = 0,
    max_worker_count: int = 1000,
    force_record: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = record_search_index_worker_fleet_target(
            db,
            worker_group=worker_group,
            recommendation_limit=recommendation_limit,
            current_worker_count=current_worker_count,
            min_worker_count=min_worker_count,
            max_worker_count=max_worker_count,
            force_record=force_record,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/worker-fleet-target-profile")
def search_worker_fleet_target_profile(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_worker_fleet_target_profile(
            db,
            limit=limit,
            worker_group=worker_group,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-fleet-target-claim-next")
def search_worker_fleet_target_claim_next(
    orchestrator_id: str,
    worker_group: str | None = None,
    visibility_timeout_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = claim_next_search_index_worker_fleet_target(
            db,
            orchestrator_id=orchestrator_id,
            worker_group=worker_group,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/worker-fleet-target-complete")
def search_worker_fleet_target_complete(
    target_id: int,
    orchestrator_id: str,
    claim_token: str,
    completion_status: str,
    observed_worker_count: int | None = None,
    error_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = complete_search_index_worker_fleet_target(
            db,
            target_id=target_id,
            orchestrator_id=orchestrator_id,
            claim_token=claim_token,
            completion_status=completion_status,
            observed_worker_count=observed_worker_count,
            error_kind=error_kind,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/worker-fleet-target-reclaim")
def search_worker_fleet_target_reclaim(
    limit: int = 100,
    worker_group: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = reclaim_expired_search_index_worker_fleet_targets(
            db,
            limit=limit,
            worker_group=worker_group,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("/work-item-liveness-alert-profile")
def search_work_item_liveness_alert_profile(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_lease_warning_threshold: int = 1,
    expired_lease_critical_threshold: int = 10,
    missing_lease_warning_threshold: int = 1,
    missing_lease_critical_threshold: int = 5,
    stale_heartbeat_warning_threshold: int = 1,
    stale_heartbeat_critical_threshold: int = 10,
    missing_heartbeat_warning_threshold: int = 1,
    missing_heartbeat_critical_threshold: int = 10,
    oldest_expired_lease_age_warning_seconds: int = 300,
    oldest_expired_lease_age_critical_seconds: int = 1800,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_item_liveness_alert_profile(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_lease_warning_threshold=expired_lease_warning_threshold,
            expired_lease_critical_threshold=expired_lease_critical_threshold,
            missing_lease_warning_threshold=missing_lease_warning_threshold,
            missing_lease_critical_threshold=missing_lease_critical_threshold,
            stale_heartbeat_warning_threshold=stale_heartbeat_warning_threshold,
            stale_heartbeat_critical_threshold=stale_heartbeat_critical_threshold,
            missing_heartbeat_warning_threshold=missing_heartbeat_warning_threshold,
            missing_heartbeat_critical_threshold=missing_heartbeat_critical_threshold,
            oldest_expired_lease_age_warning_seconds=oldest_expired_lease_age_warning_seconds,
            oldest_expired_lease_age_critical_seconds=oldest_expired_lease_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-slo-profile")
def search_work_item_slo_profile(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_item_slo_profile(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-prometheus-metrics")
def search_work_item_prometheus_metrics(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    db: Session = Depends(db_session),
) -> PlainTextResponse:
    try:
        metrics = search_index_work_item_prometheus_metrics(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )
        return PlainTextResponse(metrics, media_type="text/plain; version=0.0.4; charset=utf-8")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-prometheus-alert-rules")
def search_work_item_prometheus_alert_rules() -> PlainTextResponse:
    return PlainTextResponse(
        search_index_work_item_prometheus_alert_rules(),
        media_type="application/yaml; charset=utf-8",
    )


@router.get("/work-item-runbook-profile")
def search_work_item_runbook_profile(
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_work_item_runbook_profile(
            db,
            limit=limit,
            expiring_soon_seconds=expiring_soon_seconds,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/work-item-alert-notification-queue-profile")
def search_work_item_alert_notification_queue_profile(
    limit: int = 100,
    target_key: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return search_index_alert_notification_queue_profile(
            db,
            limit=limit,
            target_key=target_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/work-item-claim-next")
def search_work_item_claim_next(
    worker_id: str,
    visibility_timeout_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = claim_next_search_index_work_item(
            db,
            worker_id=worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/work-item-heartbeat")
def search_work_item_heartbeat(
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    worker_stage: str = "working",
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = heartbeat_search_index_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            worker_stage=worker_stage,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/work-item-renew")
def search_work_item_renew(
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    visibility_timeout_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = renew_search_index_work_item_claim(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/work-item-process-claimed")
def search_work_item_process_claimed(
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    retry_delay_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = process_claimed_search_index_work_item(
            db,
            work_item_id=work_item_id,
            worker_id=worker_id,
            claim_token=claim_token,
            retry_delay_seconds=retry_delay_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/coverage-repair-enqueue-sweep")
def search_coverage_repair_enqueue_sweep(
    limit: int = 100,
    source: str = "coverage_repair_sweeper",
    max_attempts: int = 3,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = enqueue_missing_capture_search_index_work_items(
            db,
            limit=limit,
            source=source,
            max_attempts=max_attempts,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.post("/work-item-reclaim")
def search_work_item_reclaim(
    limit: int = 100,
    retry_delay_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        result = reclaim_expired_search_index_work_items(
            db,
            limit=limit,
            retry_delay_seconds=retry_delay_seconds,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        raise


@router.get("")
def search(
    query: str = Query(default="", alias="q"),
    capture_kind: str | None = None,
    url_contains: str | None = None,
    url_id: int | None = None,
    script_version: str | None = None,
    language: str | None = None,
    readability_status: str | None = None,
    max_template_noise_ratio: float | None = None,
    min_readability_score: float | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
    include_facets: bool = False,
    include_plan: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = SearchFilters(
        capture_kind=capture_kind,
        url_contains=url_contains,
        url_id=url_id,
        script_version=script_version,
        language=language,
        readability_status=readability_status,
        max_template_noise_ratio=max_template_noise_ratio,
        min_readability_score=min_readability_score,
    )
    items = service.search_captures(
        db,
        query_text=query,
        filters=filters,
        topic=topic,
        deduplicate=deduplicate,
    )
    result: dict[str, object] = {
        "query": query,
        "filters": _route_filter_echo(filters),
        "topic": topic,
        "deduplicate": deduplicate,
        "items": items,
    }
    if include_facets:
        result["facets"] = service.summarize_search_facets(items)
        result["facets_metadata"] = {
            "source": "result_side_bounded_items",
            "item_count": len(items),
            "aggregation_scope": "returned_items",
        }
    if include_plan:
        result["search_plan"] = _route_search_plan(query=query, filters=filters, topic=topic)
    return result


def _route_filter_echo(filters: SearchFilters) -> dict[str, object]:
    return {
        field: value
        for field in _ROUTE_FILTER_FIELDS
        if (value := getattr(filters, field)) is not None
    }


def _route_search_plan(*, query: str, filters: SearchFilters, topic: str | None) -> dict[str, object]:
    return {
        "profile": "webarchiver-search-query-filter-plan-v1",
        "query": {
            "text": query,
            "mode": "full_text_terms",
        },
        "filters": {
            "source": "SearchFilters",
            "active": _route_filter_echo(filters),
            "filters_affect_rank": False,
        },
        "ranking": {
            "source": "field_weights_plus_topic_bonus",
            "topic": topic,
        },
    }
