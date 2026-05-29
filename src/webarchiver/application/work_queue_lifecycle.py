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


def _validate_hash_prefix_length(value: int) -> int:
    if isinstance(value, bool) or not 1 <= value <= 64:
        raise ValueError("hash_prefix_length must be between 1 and 64")
    return value
