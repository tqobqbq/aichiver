from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import topic_learning_service, topic_review_service
from webarchiver.db.enums import TopicPageLabel, TopicTermApprovalStatus
from webarchiver.graph.topic_link_edges import (
    build_topic_graph_feature_snapshot,
    build_topic_graph_host_domain_feature_profile,
    build_topic_link_arc_stream,
    topic_link_graph_compression_capacity_plan,
)

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])


def _required_int(value: object, *, field_name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer") from exc


def _optional_bool(value: object, *, field_name: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise HTTPException(status_code=400, detail=f"{field_name} must be a boolean")


@router.get("/queue")
def review_queue(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_review_service.review_queue(db, limit=limit)}


@router.get("/label-studio/tasks")
def label_studio_tasks(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_review_service.export_label_studio_tasks(db, limit=limit)


@router.post("/label-studio/annotations/import")
def import_label_studio_annotation(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return topic_review_service.import_label_studio_annotation(db, task=payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/review-qa-summary")
def review_qa_summary(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_review_service.review_qa_summary(db, limit=limit)


@router.get("/scorer-drift-summary")
def scorer_drift_summary(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_review_service.scorer_drift_summary(db, limit=limit)


@router.post("/labels")
def record_label(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        label = TopicPageLabel(str(payload.get("label") or "").strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid label") from exc
    row = topic_review_service.record_page_label(
        db,
        url_id=_required_int(payload.get("url_id"), field_name="url_id"),
        label=label,
        reviewer=str(payload.get("reviewer")).strip() or None if payload.get("reviewer") is not None else None,
        evidence=payload.get("evidence") if isinstance(payload.get("evidence"), dict) else None,
    )
    return {"id": row.id, "url_id": row.url_id, "label": row.label.value}


@router.get("/term-candidates")
def term_candidates(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_review_service.list_term_candidates(db, limit=limit)}


@router.post("/term-candidates/mine")
def mine_term_candidates(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 50), field_name="limit")
    return {"items": topic_review_service.mine_term_candidates(db, limit=limit)}


@router.post("/term-candidates/{candidate_id}/decision")
def decide_term_candidate(
    candidate_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        status = TopicTermApprovalStatus(str(payload.get("status") or "").strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid status") from exc
    row = topic_review_service.record_term_candidate_decision(
        db,
        candidate_id=candidate_id,
        status=status,
        reviewer=str(payload.get("reviewer")).strip() or None if payload.get("reviewer") is not None else None,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="term candidate not found")
    row_status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return {"id": row.id, "term": row.term, "status": row_status}


@router.post("/training-examples/export")
def export_training_examples(payload: dict[str, object] | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    return {"items": topic_review_service.export_training_examples(db, limit=limit)}


@router.post("/training-examples/snapshot")
def snapshot_training_examples(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    raw_scorer_version = body.get("scorer_version")
    scorer_version = str(raw_scorer_version).strip() if raw_scorer_version is not None else None
    return topic_review_service.create_training_dataset_snapshot(
        db,
        limit=limit,
        scorer_version=scorer_version,
    )


@router.post("/learning-runs")
def create_learning_run(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    raw_base_scorer_version = body.get("base_scorer_version")
    base_scorer_version = str(raw_base_scorer_version).strip() if raw_base_scorer_version is not None else None
    return topic_learning_service.create_learning_run(
        db,
        limit=limit,
        auto_activate=_optional_bool(body.get("auto_activate"), field_name="auto_activate", default=True),
        base_scorer_version=base_scorer_version,
    )


@router.get("/learning-runs")
def learning_runs(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_learning_runs(db, limit=limit)}


@router.get("/scorer-versions")
def scorer_versions(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_scorer_versions(db, limit=limit)}


@router.get("/scorer-deployment-profile")
def scorer_deployment_profile(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_learning_service.scorer_deployment_profile(db, limit=limit)


@router.get("/scorer-maintenance-profile")
def scorer_maintenance_profile(limit: int = 500, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_learning_service.topic_scorer_maintenance_profile(db, limit=limit)


@router.get("/scorer-promotion-risk-profile")
def scorer_promotion_risk_profile(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_learning_service.scorer_promotion_risk_profile(db, limit=limit)


@router.get("/frontier-exploration-policy-profile")
def frontier_exploration_policy_profile(
    limit: int = 50,
    target_exploration_rate: float = 0.1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_exploration_policy_profile(
            db,
            limit=limit,
            target_exploration_rate=target_exploration_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-logged-bandit-feedback-capacity-plan")
def frontier_logged_bandit_feedback_capacity_plan(
    expected_decision_count: int = 100_000_000_000,
    logged_feedback_sample_rate: float = 0.1,
    average_feedback_row_bytes: int = 256,
    candidate_action_log_rate: float = 0.01,
    average_candidate_actions_per_decision: int = 20,
    average_candidate_action_row_bytes: int = 96,
    average_reward_join_row_bytes: int = 128,
    retained_policy_count: int = 4,
    average_policy_eval_row_bytes: int = 64,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_logged_bandit_feedback_capacity_plan(
            expected_decision_count=expected_decision_count,
            logged_feedback_sample_rate=logged_feedback_sample_rate,
            average_feedback_row_bytes=average_feedback_row_bytes,
            candidate_action_log_rate=candidate_action_log_rate,
            average_candidate_actions_per_decision=average_candidate_actions_per_decision,
            average_candidate_action_row_bytes=average_candidate_action_row_bytes,
            average_reward_join_row_bytes=average_reward_join_row_bytes,
            retained_policy_count=retained_policy_count,
            average_policy_eval_row_bytes=average_policy_eval_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/feature-log-capacity-plan")
def feature_log_capacity_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    labeled_sample_rate: float = 0.02,
    average_feature_log_bytes: int = 512,
    retained_scorer_version_count: int = 8,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_feature_log_capacity_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            labeled_sample_rate=labeled_sample_rate,
            average_feature_log_bytes=average_feature_log_bytes,
            retained_scorer_version_count=retained_scorer_version_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-ltr-feature-store-profile")
def frontier_ltr_feature_store_profile(limit: int = 500, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_ltr_feature_store_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-ranking-feedback-readiness-profile")
def frontier_ranking_feedback_readiness_profile(
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_ranking_feedback_readiness_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-reward-join-profile")
def frontier_reward_join_profile(
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_reward_join_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-candidate-action-profile")
def frontier_candidate_action_profile(
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_candidate_action_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-reward-training-export-readiness-profile")
def frontier_reward_training_export_readiness_profile(
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_reward_training_export_readiness_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-reward-training-snapshot-manifest-plan")
def frontier_reward_training_snapshot_manifest_plan(
    limit: int = 500,
    export_shard_count: int = 4096,
    checkpoint_interval_days: int = 7,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_reward_training_snapshot_manifest_plan(
            db,
            limit=limit,
            export_shard_count=export_shard_count,
            checkpoint_interval_days=checkpoint_interval_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/scorer-feature-cache-plan")
def scorer_feature_cache_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    scored_url_fraction_per_day: float = 0.05,
    average_feature_cache_row_bytes: int = 384,
    cache_hit_rate: float = 0.85,
    retained_scorer_version_count: int = 2,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_scorer_feature_cache_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            scored_url_fraction_per_day=scored_url_fraction_per_day,
            average_feature_cache_row_bytes=average_feature_cache_row_bytes,
            cache_hit_rate=cache_hit_rate,
            retained_scorer_version_count=retained_scorer_version_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/topic-embedding-capacity-plan")
def topic_embedding_capacity_plan(
    expected_document_count: int = 1_000_000_000,
    embedding_dimension: int = 384,
    bytes_per_dimension: int = 2,
    retained_embedding_versions: int = 2,
    indexed_document_fraction: float = 0.2,
    hnsw_index_overhead_ratio: float = 1.5,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_embedding_capacity_plan(
            expected_document_count=expected_document_count,
            embedding_dimension=embedding_dimension,
            bytes_per_dimension=bytes_per_dimension,
            retained_embedding_versions=retained_embedding_versions,
            indexed_document_fraction=indexed_document_fraction,
            hnsw_index_overhead_ratio=hnsw_index_overhead_ratio,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/scorer-refresh-backlog-plan")
def scorer_refresh_backlog_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    stale_score_fraction: float = 0.2,
    refresh_capacity_per_day: int = 25_000_000,
    target_refresh_days: int = 7,
    average_refresh_marker_bytes: int = 128,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_scorer_refresh_backlog_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            stale_score_fraction=stale_score_fraction,
            refresh_capacity_per_day=refresh_capacity_per_day,
            target_refresh_days=target_refresh_days,
            average_refresh_marker_bytes=average_refresh_marker_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/active-learning-sample-plan")
def active_learning_sample_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    uncertain_candidate_rate: float = 0.04,
    novelty_candidate_rate: float = 0.01,
    target_review_sample_rate: float = 0.1,
    average_candidate_row_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_active_learning_sample_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            uncertain_candidate_rate=uncertain_candidate_rate,
            novelty_candidate_rate=novelty_candidate_rate,
            target_review_sample_rate=target_review_sample_rate,
            average_candidate_row_bytes=average_candidate_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/active-learning-candidates")
def active_learning_candidates(
    limit: int = 100,
    candidate_pool_limit: int = 1000,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_learning_service.select_topic_active_learning_candidates(
            db,
            limit=limit,
            candidate_pool_limit=candidate_pool_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/active-learning-retention-plan")
def active_learning_retention_plan(
    expected_candidate_count_per_day: int = 5_000_000,
    hot_retention_days: int = 14,
    cold_retention_days: int = 180,
    average_candidate_row_bytes: int = 192,
    review_completion_rate: float = 0.35,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_active_learning_retention_plan(
            expected_candidate_count_per_day=expected_candidate_count_per_day,
            hot_retention_days=hot_retention_days,
            cold_retention_days=cold_retention_days,
            average_candidate_row_bytes=average_candidate_row_bytes,
            review_completion_rate=review_completion_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/active-learning-aging-pressure-plan")
def active_learning_aging_pressure_plan(
    expected_candidate_count_per_day: int = 5_000_000,
    review_capacity_per_day: int = 1_500_000,
    hot_retention_days: int = 14,
    target_backlog_days: int = 7,
    average_candidate_row_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return topic_learning_service.topic_active_learning_aging_pressure_plan(
            expected_candidate_count_per_day=expected_candidate_count_per_day,
            review_capacity_per_day=review_capacity_per_day,
            hot_retention_days=hot_retention_days,
            target_backlog_days=target_backlog_days,
            average_candidate_row_bytes=average_candidate_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/frontier-shard-capacity-plan")
def frontier_shard_capacity_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    ready_queue_fraction: float = 0.05,
    average_ready_row_bytes: int = 160,
    shard_count: int = 4096,
    worker_count: int = 512,
    target_rows_per_worker: int = 100_000,
) -> dict[str, object]:
    try:
        return topic_learning_service.frontier_shard_capacity_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            ready_queue_fraction=ready_queue_fraction,
            average_ready_row_bytes=average_ready_row_bytes,
            shard_count=shard_count,
            worker_count=worker_count,
            target_rows_per_worker=target_rows_per_worker,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/scorer-versions/{scorer_version_id}/activate")
def activate_scorer_version(
    scorer_version_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    reviewer = str(body.get("reviewer")).strip() or None if body.get("reviewer") is not None else None
    row = topic_learning_service.activate_scorer_version(
        db,
        scorer_version_id=scorer_version_id,
        reviewer=reviewer,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="scorer version not found")
    return row


@router.get("/branch-yield-metrics")
def branch_yield_metrics(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_branch_yield_metrics(db, limit=limit)}


@router.get("/topic-link-arc-stream")
def topic_link_arc_stream(
    limit: int = 1000,
    after_source_url_id: int | None = None,
    after_target_url_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if (after_source_url_id is None) != (after_target_url_id is None):
        raise HTTPException(
            status_code=400,
            detail="after_source_url_id and after_target_url_id must be provided together",
        )
    return build_topic_link_arc_stream(
        db,
        limit=limit,
        after_source_url_id=after_source_url_id,
        after_target_url_id=after_target_url_id,
    )


@router.get("/topic-graph-feature-snapshot")
def topic_graph_feature_snapshot(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    return build_topic_graph_feature_snapshot(db, limit=limit)


@router.get("/topic-graph-host-domain-feature-profile")
def topic_graph_host_domain_feature_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    return build_topic_graph_host_domain_feature_profile(db, limit=limit)


@router.get("/topic-link-graph-compression-capacity-plan")
def topic_link_graph_compression_capacity_plan_route(
    expected_url_id_count: int = 1_000_000_000,
    expected_arc_count: int = 100_000_000_000,
    naive_row_bytes: int = 64,
    varint_arc_bytes: int = 6,
    webgraph_arc_bits: int = 4,
    vertex_index_row_bytes: int = 16,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return topic_link_graph_compression_capacity_plan(
            expected_url_id_count=expected_url_id_count,
            expected_arc_count=expected_arc_count,
            naive_row_bytes=naive_row_bytes,
            varint_arc_bytes=varint_arc_bytes,
            webgraph_arc_bits=webgraph_arc_bits,
            vertex_index_row_bytes=vertex_index_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/branch-yield-metrics/recompute")
def recompute_branch_yield_metrics(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    raw_scorer_version = body.get("scorer_version")
    scorer_version = str(raw_scorer_version).strip() if raw_scorer_version is not None else None
    return topic_learning_service.recompute_branch_yield_metrics(db, scorer_version=scorer_version)
