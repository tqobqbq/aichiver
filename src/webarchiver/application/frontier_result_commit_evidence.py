from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar

from webarchiver.application.work_queue_lifecycle import claim_token_hash_prefix as _claim_token_hash_prefix


@dataclass(frozen=True, slots=True)
class FrontierClaimUpdate:
    attempt_status: str
    claim_marker_status: str

    _PROFILE: ClassVar[str] = "frontier-claim-update-contract-v1"
    _STAGE_NAMES: ClassVar[tuple[str, ...]] = (
        "scheduler_claim",
        "capture_execute",
        "frontier_state_update",
    )
    _ALLOWED_CLAIM_MARKER_STATUSES: ClassVar[tuple[str, ...]] = (
        "claimed",
        "completed",
        "failed",
        "blocked",
        "expired",
    )
    _ATTEMPT_TO_CLAIM_MARKER_STATUS: ClassVar[dict[str, str]] = {
        "captured": "completed",
        "trial_captured": "completed",
        "failed": "failed",
        "trial_failed": "failed",
        "blocked_trial_quota": "blocked",
        "expired": "expired",
    }

    @classmethod
    def stage_names(cls) -> tuple[str, ...]:
        return cls._STAGE_NAMES

    @classmethod
    def allowed_claim_marker_statuses(cls) -> tuple[str, ...]:
        return cls._ALLOWED_CLAIM_MARKER_STATUSES

    @classmethod
    def for_attempt_status(cls, attempt_status: str) -> "FrontierClaimUpdate":
        try:
            claim_marker_status = cls._ATTEMPT_TO_CLAIM_MARKER_STATUS[attempt_status]
        except KeyError as exc:
            raise ValueError(f"unsupported frontier attempt status: {attempt_status}") from exc
        return cls(attempt_status=attempt_status, claim_marker_status=claim_marker_status)

    def as_json(self) -> dict[str, object]:
        return {
            "profile": self._PROFILE,
            "stage_names": list(self._STAGE_NAMES),
            "attempt_status": self.attempt_status,
            "claim_marker_status": self.claim_marker_status,
            "stage_statuses": {
                "scheduler_claim": "claimed",
                "capture_execute": self.attempt_status,
                "frontier_state_update": self.claim_marker_status,
            },
        }


def claim_update_json(*, attempt_status: str) -> dict[str, object]:
    return FrontierClaimUpdate.for_attempt_status(attempt_status).as_json()


def result_commit_evidence(
    *,
    attempt: Any,
    attempt_status: str,
) -> dict[str, object]:
    claim_marker_id = attempt.claim_marker_id
    attempt_id = attempt.id
    url_id = attempt.url_id
    return {
        "profile": "temporal-inspired-frontier-result-commit-v1",
        "commit_key": (
            f"claim-marker:{claim_marker_id if claim_marker_id is not None else 'unknown'}:"
            f"attempt:{attempt_id if attempt_id is not None else 'unknown'}:"
            f"url:{url_id if url_id is not None else 'unknown'}"
        ),
        "idempotency_scope": "claim_marker_attempt_url",
        "url_id": url_id,
        "claim_marker_id": claim_marker_id,
        "frontier_attempt_id": attempt_id,
        "attempt_status": attempt_status,
        "requires_matching_claim_token": True,
        "at_least_once_risk": True,
        "limitations": [
            "evidence_only",
            "not_frontier_result_commit_ledger_write",
            "not_exactly_once_commit",
        ],
    }


def mark_result_commit_ledger_limitations(
    evidence: dict[str, object],
    *,
    atomic_upsert: bool = False,
) -> None:
    raw_limitations = evidence.get("limitations")
    limitations = [str(item) for item in raw_limitations] if isinstance(raw_limitations, list) else []
    limitations = [
        item
        for item in limitations
        if item not in {"evidence_only", "not_frontier_result_commit_ledger_write"}
    ]
    if atomic_upsert:
        limitations = [item for item in limitations if item != "not_atomic_database_upsert"]
    elif "not_atomic_database_upsert" not in limitations:
        limitations.append("not_atomic_database_upsert")
    if "not_exactly_once_commit" not in limitations:
        limitations.append("not_exactly_once_commit")
    evidence["limitations"] = limitations


def claim_token_hash_prefix(lease: Any | None) -> str | None:
    if lease is None:
        return None
    claim_token = getattr(lease, "lease_token", None)
    if claim_token is None:
        return None
    stored_prefix = getattr(lease, "claim_token_hash_prefix", None)
    if isinstance(stored_prefix, str) and stored_prefix:
        return stored_prefix
    return _claim_token_hash_prefix(str(claim_token))


def result_commit_ledger_json(
    *,
    result: dict[str, object],
    evidence: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": "frontier-result-commit-ledger-entry-v1",
        "frontier_result_commit": dict(evidence),
        "result_status": result.get("status"),
        "capture_id": result.get("capture_id"),
        "capture_kind": result.get("capture_kind"),
        "script_id": result.get("script_id"),
        "script_path": result.get("script_path"),
        "ready_queue_id": result.get("ready_queue_id"),
        "default_run_next_source": result.get("default_run_next_source"),
    }


def reclaim_evidence(
    *,
    limit: int,
    lease_ttl: timedelta,
) -> dict[str, object]:
    return {
        "profile": "sqs-bullmq-inspired-stalled-claim-reclaim-v1",
        "source": "manual_reclaim_expired_ready_queue_claims",
        "visibility_timeout_seconds": int(lease_ttl.total_seconds()),
        "reclaim_limit": limit,
        "reclaim_action": "expire_claim_and_selected_attempt",
        "requeues_url_immediately": False,
        "at_least_once_risk": True,
        "limitations": [
            "not_background_reclaim_scheduler",
            "not_dead_letter_queue",
            "not_lock_renewal_protocol",
        ],
    }
