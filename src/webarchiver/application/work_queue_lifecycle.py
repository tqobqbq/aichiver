from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import secrets


@dataclass(frozen=True, slots=True)
class ClaimToken:
    token: str
    token_hash: str
    token_hash_prefix: str


@dataclass(frozen=True, slots=True)
class AppliedClaim:
    token: str
    token_hash: str
    token_hash_prefix: str
    claim_count: int


@dataclass(frozen=True, slots=True)
class ActiveClaimValidation:
    result: str | None
    claim_token_hash_prefix: str | None
    claim_expires_at: datetime | None

    @property
    def ok(self) -> bool:
        return self.result is None

    def claim_expires_at_or(self, fallback: datetime) -> datetime:
        return self.claim_expires_at if self.claim_expires_at is not None else fallback


@dataclass(frozen=True, slots=True)
class StaleClaimReclaim:
    previous_claim: dict[str, object]
    claim_count: int
    dead_letter: bool
    request_status: str
    reclaim_action: str


def claim_token_hash(claim_token: str) -> str:
    return hashlib.sha256(claim_token.encode("utf-8")).hexdigest()


def claim_token_hash_prefix(claim_token: str, *, hash_prefix_length: int = 16) -> str:
    hash_prefix_length = _validate_hash_prefix_length(hash_prefix_length)
    return claim_token_hash(claim_token)[:hash_prefix_length]


def claim_token_hash_prefix_from_hash(value: object, *, hash_prefix_length: int = 16) -> str | None:
    hash_prefix_length = _validate_hash_prefix_length(hash_prefix_length)
    if not isinstance(value, str):
        return None
    claim_hash = value.strip().lower()
    if len(claim_hash) < hash_prefix_length:
        return None
    prefix = claim_hash[:hash_prefix_length]
    if not all(character in "0123456789abcdef" for character in prefix):
        return None
    return prefix


def issue_claim_token(*, token_bytes: int = 32, hash_prefix_length: int = 16) -> ClaimToken:
    if isinstance(token_bytes, bool) or token_bytes < 16:
        raise ValueError("token_bytes must be >= 16")
    hash_prefix_length = _validate_hash_prefix_length(hash_prefix_length)
    token = secrets.token_urlsafe(token_bytes)
    token_hash = claim_token_hash(token)
    return ClaimToken(
        token=token,
        token_hash=token_hash,
        token_hash_prefix=token_hash[:hash_prefix_length],
    )


def validate_visibility_timeout_seconds(value: object, *, max_seconds: int = 3600) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > max_seconds
    ):
        raise ValueError(f"visibility_timeout_seconds must be between 1 and {max_seconds}")
    return value


def validate_retry_delay_seconds(value: object, *, max_seconds: int = 86_400) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("retry_delay_seconds must be an integer")
    if value < 0 or value > max_seconds:
        raise ValueError(f"retry_delay_seconds must be between 0 and {max_seconds}")
    return value


def retry_due_at(observed_at: datetime, retry_delay_seconds: int) -> datetime:
    delay_seconds = validate_retry_delay_seconds(retry_delay_seconds)
    return observed_at + timedelta(seconds=delay_seconds)


def validate_retry_backoff_seconds(
    value: object,
    *,
    field_name: str,
    max_seconds: int = 86_400,
) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer")
    try:
        seconds = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc
    if seconds < 1 or seconds > max_seconds:
        raise ValueError(f"{field_name} must be between 1 and {max_seconds}")
    return seconds


def validate_retry_count(
    value: object,
    *,
    field_name: str = "max_retry_count",
    max_value: int = 100,
) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer")
    try:
        retry_count = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc
    if retry_count < 1 or retry_count > max_value:
        raise ValueError(f"{field_name} must be between 1 and {max_value}")
    return retry_count


def validate_max_attempts(value: object, *, field_name: str = "max_attempts", max_value: int = 100) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > max_value:
        raise ValueError(f"{field_name} must be between 1 and {max_value}")
    return value


def claim_expires_at(claimed_at: datetime, visibility_timeout_seconds: int) -> datetime:
    timeout_seconds = validate_visibility_timeout_seconds(visibility_timeout_seconds)
    return claimed_at + timedelta(seconds=timeout_seconds)


def claim_has_expired(claim_expires_at: object, now: datetime) -> bool:
    if not isinstance(claim_expires_at, datetime):
        return False
    return claim_expires_at < now


def claim_token_matches(*, claim_token: str, expected_hash: str | None) -> bool:
    if not expected_hash:
        return False
    return claim_token_hash(claim_token) == expected_hash


def row_claim_count(row: object) -> int:
    value = getattr(row, "claim_count", None)
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    return 0


def claim_metadata_snapshot(row: object) -> dict[str, object]:
    return {
        "claimed_by_worker": _optional_text(getattr(row, "claimed_by_worker", None)),
        "claimed_at": _datetime_isoformat(getattr(row, "claimed_at", None)),
        "claim_expires_at": _datetime_isoformat(getattr(row, "claim_expires_at", None)),
        "claim_token_hash_prefix": _optional_text(getattr(row, "claim_token_hash_prefix", None)),
        "claim_count": row_claim_count(row),
    }


def apply_claim(
    row: object,
    *,
    worker_id: str,
    claimed_at: datetime,
    claim_expires_at: datetime,
    claim_token: ClaimToken | None = None,
    status_field: str = "request_status",
) -> AppliedClaim:
    claim_token = claim_token or issue_claim_token()
    claim_count = row_claim_count(row) + 1
    setattr(row, status_field, "claimed")
    setattr(row, "claimed_by_worker", worker_id)
    setattr(row, "claimed_at", claimed_at)
    setattr(row, "claim_expires_at", claim_expires_at)
    setattr(row, "claim_token_hash", claim_token.token_hash)
    setattr(row, "claim_token_hash_prefix", claim_token.token_hash_prefix)
    setattr(row, "claim_count", claim_count)
    return AppliedClaim(
        token=claim_token.token,
        token_hash=claim_token.token_hash,
        token_hash_prefix=claim_token.token_hash_prefix,
        claim_count=claim_count,
    )


def claim_metadata_json(
    *,
    profile: str,
    worker_id: str,
    claimed_at: datetime,
    claim_expires_at: datetime,
    visibility_timeout_seconds: int,
    claim_token_hash_prefix: str,
    claim_count: int,
    execution_policy: dict[str, object] | None = None,
    extra_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "profile": profile,
        "worker_id": worker_id,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_count": claim_count,
    }
    if extra_metadata:
        payload.update(extra_metadata)
    if execution_policy is not None:
        payload["execution_policy"] = execution_policy
    return payload


def validate_active_claim(
    row: object,
    *,
    worker_id: str,
    claim_token: str,
    now: datetime,
    inactive_result: str,
    status_field: str = "request_status",
) -> ActiveClaimValidation:
    claim_token_hash_prefix = _optional_text(getattr(row, "claim_token_hash_prefix", None))
    current_claim_expires_at = getattr(row, "claim_expires_at", None)
    claim_expires_at_value = current_claim_expires_at if isinstance(current_claim_expires_at, datetime) else None
    if _optional_text(getattr(row, status_field, None)) != "claimed":
        return ActiveClaimValidation(inactive_result, claim_token_hash_prefix, claim_expires_at_value)
    if _optional_text(getattr(row, "claimed_by_worker", None)) != worker_id:
        return ActiveClaimValidation("worker_mismatch", claim_token_hash_prefix, claim_expires_at_value)
    if claim_has_expired(current_claim_expires_at, now):
        return ActiveClaimValidation("claim_expired", claim_token_hash_prefix, claim_expires_at_value)
    expected_claim_token_hash = _optional_text(getattr(row, "claim_token_hash", None))
    if not claim_token_matches(claim_token=claim_token, expected_hash=expected_claim_token_hash):
        return ActiveClaimValidation("claim_token_mismatch", claim_token_hash_prefix, claim_expires_at_value)
    return ActiveClaimValidation(None, claim_token_hash_prefix, claim_expires_at_value)


def apply_claim_renewal(
    row: object,
    *,
    profile: str,
    worker_id: str,
    renewed_at: datetime,
    claim_expires_at: datetime,
    visibility_timeout_seconds: int,
    claim_token_hash_prefix: str | None,
    execution_policy: dict[str, object] | None = None,
    extra_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    previous_claim = claim_metadata_snapshot(row)
    setattr(row, "claim_expires_at", claim_expires_at)
    payload: dict[str, object] = {
        "profile": profile,
        "worker_id": worker_id,
        "renewed_at": renewed_at.isoformat(),
        "previous_claim": previous_claim,
        "claim_expires_at": claim_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_count": row_claim_count(row),
    }
    if extra_metadata:
        payload.update(extra_metadata)
    if execution_policy is not None:
        payload["execution_policy"] = execution_policy
    setattr(row, "claim_json", payload)
    return previous_claim


def apply_claim_completion(
    row: object,
    *,
    completion_status: str,
    completed_at: datetime,
    completion_json: dict[str, object],
    status_field: str = "request_status",
) -> None:
    setattr(row, status_field, completion_status)
    setattr(row, "completed_at", completed_at)
    setattr(row, "completion_status", completion_status)
    setattr(row, "completion_json", completion_json)


def clear_claim(row: object) -> None:
    setattr(row, "claimed_by_worker", None)
    setattr(row, "claimed_at", None)
    setattr(row, "claim_expires_at", None)
    setattr(row, "claim_token_hash", None)
    setattr(row, "claim_token_hash_prefix", None)


def apply_stale_claim_reclaim(
    row: object,
    *,
    max_stalled_count: int,
    pending_status: str = "pending",
    dead_letter_status: str = "failed",
    status_field: str = "request_status",
) -> StaleClaimReclaim:
    previous_claim = claim_metadata_snapshot(row)
    claim_count = row_claim_count(row)
    dead_letter = claim_count >= max_stalled_count
    request_status = dead_letter_status if dead_letter else pending_status
    setattr(row, status_field, request_status)
    clear_claim(row)
    return StaleClaimReclaim(
        previous_claim=previous_claim,
        claim_count=claim_count,
        dead_letter=dead_letter,
        request_status=request_status,
        reclaim_action="dead_letter_failed" if dead_letter else "requeue_pending",
    )


def _validate_hash_prefix_length(value: int) -> int:
    if isinstance(value, bool) or not 1 <= value <= 64:
        raise ValueError("hash_prefix_length must be between 1 and 64")
    return value


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _datetime_isoformat(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return None
