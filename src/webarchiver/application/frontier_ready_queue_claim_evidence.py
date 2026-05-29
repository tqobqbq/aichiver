from __future__ import annotations

from datetime import datetime
from typing import Any

from webarchiver.application.work_queue_lifecycle import (
    claim_token_hash as _claim_token_hash,
    claim_token_hash_prefix_from_hash as _claim_token_hash_prefix_from_hash,
)


def validate_worker_claim_request(
    *,
    require_worker_lease: bool,
    worker_id: str | None,
    worker_lease_generation: int | None,
) -> None:
    if require_worker_lease and (worker_id is None or worker_lease_generation is None):
        raise ValueError(
            "worker_id and worker_lease_generation are required when ready queue worker lease policy is required"
        )
    if worker_id is None and worker_lease_generation is None:
        return
    if not isinstance(worker_id, str) or not worker_id:
        raise ValueError("worker_id is required when worker_lease_generation is provided")
    if (
        worker_lease_generation is None
        or isinstance(worker_lease_generation, bool)
        or not isinstance(worker_lease_generation, int)
        or worker_lease_generation < 1
    ):
        raise ValueError("worker_lease_generation must be >= 1 when worker_id is provided")


def worker_shard_filter_evidence(
    *,
    worker_id: str,
    worker_lease_generation: int | None,
    explicit_shard_id: int | None,
    owned_shard_ids: list[int],
) -> dict[str, object]:
    return {
        "profile": "kubernetes-inspired-ready-queue-worker-shard-filter-v1",
        "source": "frontier_worker_leases",
        "worker_id": worker_id,
        "worker_lease_generation": worker_lease_generation,
        "explicit_shard_id": explicit_shard_id,
        "owned_shard_ids": owned_shard_ids,
    }


def worker_claim_evidence(*, lease: Any) -> dict[str, object]:
    return {
        "profile": "kubernetes-inspired-ready-queue-worker-claim-v1",
        "source": "frontier_worker_leases",
        "worker_lease_id": lease.id,
        "worker_id": lease.worker_id,
        "worker_lease_generation": lease.lease_generation,
        "shard_id": lease.shard_id,
        "expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
    }


def claim_locking_evidence() -> dict[str, object]:
    return {
        "profile": "postgres-skip-locked-ready-queue-claim-locking-v1",
        "source": "claim_frontier_ready_queue_item",
        "row_lock": "FOR UPDATE SKIP LOCKED",
        "scope": "ready_queue_claim",
        "limitations": [
            "execution_after_claim_is_synchronous",
            "not_single_sql_dequeue_update",
            "not_exactly_once_commit",
        ],
    }


def row_claim_json(
    *,
    lease: Any,
    attempt: Any,
    crawl_job: Any,
    claimed_at: datetime,
    include_claim_token: bool,
    worker_claim_evidence_json: dict[str, object] | None = None,
) -> dict[str, object]:
    claim_token_hash = lease.claim_token_hash
    if claim_token_hash is None:
        claim_token_hash = _claim_token_hash(lease.lease_token)
    claim_token_hash_prefix = lease.claim_token_hash_prefix or _claim_token_hash_prefix_from_hash(claim_token_hash)
    claim = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
        "status": "claimed",
        "claimed_at": claimed_at.isoformat(),
        "claim_marker_id": lease.id,
        "claim_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
        "claim_token_hash": claim_token_hash,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "frontier_attempt_id": attempt.id,
        "crawl_job_id": crawl_job.id,
    }
    if include_claim_token:
        claim["claim_token"] = lease.lease_token
    if worker_claim_evidence_json is not None:
        claim["worker_claim_evidence"] = worker_claim_evidence_json
    return claim


def public_claim_payload(
    *,
    ready_row: Any,
    url: Any,
    crawl_job: Any,
    lease: Any,
    attempt: Any,
    claimed_at: datetime,
    worker_claim_evidence_json: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
        "source": "frontier_ready_queue",
        "status": "claimed",
        "ready_queue_id": ready_row.id,
        "url_id": url.id,
        "crawl_job_id": crawl_job.id,
        "claim_marker_id": lease.id,
        "claim_token": lease.lease_token,
        "claim_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
        "claim_token_returned_once": True,
        "frontier_attempt_id": attempt.id,
        "claimed_at": claimed_at.isoformat(),
        "claim_locking_evidence": claim_locking_evidence(),
        "limitations": [
            "single_row_claim_only",
            "not_run_next_execution_path",
            "not_exactly_once_commit",
        ],
    }
    if worker_claim_evidence_json is not None:
        payload["worker_claim_evidence"] = worker_claim_evidence_json
    return payload
