from __future__ import annotations

import math
from typing import Any

from webarchiver.db.models import FrontierReadyQueue

_POSTGRES_INT_MIN = -2_147_483_648
_POSTGRES_INT_MAX = 2_147_483_647


def topic_score_bucket(value: object) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    score = int(value)
    if score < 0:
        score = 0
    elif score > 100:
        score = 100
    bucket = score // 10
    if bucket < 0:
        return 0
    if bucket > 10:
        return 10
    return bucket


def branch_yield_score(value: object) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    rounded = int(round(value))
    if rounded < _POSTGRES_INT_MIN:
        return _POSTGRES_INT_MIN
    if rounded > _POSTGRES_INT_MAX:
        return _POSTGRES_INT_MAX
    return rounded


def claim_ordering(*, single_shard_scan: bool) -> list[Any]:
    if single_shard_scan:
        return [
            FrontierReadyQueue.shard_id.asc(),
            FrontierReadyQueue.ready_bucket.asc(),
            FrontierReadyQueue.topic_score_bucket.desc(),
            FrontierReadyQueue.branch_yield_score.desc(),
            FrontierReadyQueue.ready_at.asc(),
            FrontierReadyQueue.priority_desc.asc(),
            FrontierReadyQueue.url_id.asc(),
        ]
    return [
        FrontierReadyQueue.ready_bucket.asc(),
        FrontierReadyQueue.topic_score_bucket.desc(),
        FrontierReadyQueue.branch_yield_score.desc(),
        FrontierReadyQueue.ready_at.asc(),
        FrontierReadyQueue.priority_desc.asc(),
        FrontierReadyQueue.shard_id.asc(),
        FrontierReadyQueue.url_id.asc(),
    ]


def claim_order_policy(*, single_shard_scan: bool) -> dict[str, object]:
    if single_shard_scan:
        return {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
            "scope": "single_shard_hot_key_order",
            "ordering_fields": [
                "shard_id",
                "ready_bucket",
                "topic_score_bucket_desc",
                "branch_yield_score_desc",
                "ready_at",
                "priority_desc",
                "url_id",
            ],
            "fairness_policy": "caller_or_worker_owned_shard_scope",
        }
    return {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
        "scope": "global_ready_bucket_topic_order",
        "ordering_fields": [
            "ready_bucket",
            "topic_score_bucket_desc",
            "branch_yield_score_desc",
            "ready_at",
            "priority_desc",
            "shard_id",
            "url_id",
        ],
        "fairness_policy": "shard_id_tie_breaker_only_to_avoid_low_shard_bias",
    }


def claim_ordering_evidence(
    *,
    topic_score_bucket: int,
    branch_yield_score: int,
) -> dict[str, object]:
    return {
        "profile": "frontier-ready-queue-topic-aware-claim-ordering-v1",
        "topic_score_bucket": topic_score_bucket,
        "branch_yield_score": branch_yield_score,
        "limitations": [
            "bucketed_topic_score_only",
            "not_runtime_recompute_at_claim",
            "not_replacement_for_priority_score",
        ],
    }
