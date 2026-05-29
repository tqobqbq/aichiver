from datetime import datetime, timezone

import pytest

from webarchiver.application.work_queue_lifecycle import (
    claim_expires_at,
    claim_has_expired,
    claim_token_hash,
    claim_token_hash_prefix,
    claim_token_hash_prefix_from_hash,
    claim_token_matches,
    issue_claim_token,
    retry_due_at,
    validate_max_attempts,
    validate_retry_backoff_seconds,
    validate_retry_count,
    validate_retry_delay_seconds,
    validate_visibility_timeout_seconds,
)


def test_issue_claim_token_returns_hash_only_metadata() -> None:
    claim = issue_claim_token()

    assert len(claim.token) >= 16
    assert claim.token_hash == claim_token_hash(claim.token)
    assert claim.token_hash_prefix == claim_token_hash_prefix(claim.token)
    assert claim_token_matches(claim_token=claim.token, expected_hash=claim.token_hash)
    assert not claim_token_matches(claim_token="wrong-token", expected_hash=claim.token_hash)


def test_claim_token_hash_prefix_uses_validated_prefix_length() -> None:
    assert claim_token_hash_prefix("claim-token", hash_prefix_length=8) == claim_token_hash("claim-token")[:8]


@pytest.mark.parametrize("value", [False, True, 0, 65])
def test_claim_token_hash_prefix_rejects_invalid_prefix_length(value: object) -> None:
    with pytest.raises(ValueError, match="hash_prefix_length must be between 1 and 64"):
        claim_token_hash_prefix("claim-token", hash_prefix_length=value)  # type: ignore[arg-type]


def test_claim_token_hash_prefix_from_hash_accepts_stored_hash_values() -> None:
    claim_hash = claim_token_hash("claim-token")

    assert claim_token_hash_prefix_from_hash(claim_hash) == claim_hash[:16]
    assert claim_token_hash_prefix_from_hash(claim_hash.upper(), hash_prefix_length=8) == claim_hash[:8]


@pytest.mark.parametrize("value", [None, "", "abc", "not-a-hex-hash-value"])
def test_claim_token_hash_prefix_from_hash_rejects_invalid_hash_values(value: object) -> None:
    assert claim_token_hash_prefix_from_hash(value) is None


@pytest.mark.parametrize("value", [1, 300, 3600])
def test_validate_visibility_timeout_seconds_accepts_valid_bounds(value: int) -> None:
    assert validate_visibility_timeout_seconds(value) == value


@pytest.mark.parametrize("value", [False, True, 0, 3601, "300"])
def test_validate_visibility_timeout_seconds_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="visibility_timeout_seconds must be between 1 and 3600"):
        validate_visibility_timeout_seconds(value)


@pytest.mark.parametrize("value", [0, 300, 86_400])
def test_validate_retry_delay_seconds_accepts_valid_bounds(value: int) -> None:
    assert validate_retry_delay_seconds(value) == value


@pytest.mark.parametrize("value", [False, True, -1, 86_401, "300"])
def test_validate_retry_delay_seconds_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="retry_delay_seconds must be"):
        validate_retry_delay_seconds(value)


@pytest.mark.parametrize("value", [1, 3, 100])
def test_validate_max_attempts_accepts_valid_bounds(value: int) -> None:
    assert validate_max_attempts(value) == value


@pytest.mark.parametrize("value", [False, True, 0, 101, "3"])
def test_validate_max_attempts_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="max_attempts must be between 1 and 100"):
        validate_max_attempts(value)


def test_validate_max_attempts_supports_field_name_and_max_value() -> None:
    assert validate_max_attempts(4, field_name="max_attempt_count", max_value=10) == 4
    with pytest.raises(ValueError, match="max_attempt_count must be between 1 and 10"):
        validate_max_attempts(11, field_name="max_attempt_count", max_value=10)


def test_claim_expires_at_uses_validated_timeout() -> None:
    claimed_at = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)

    assert claim_expires_at(claimed_at, 90) == datetime(2026, 5, 28, 12, 1, 30, tzinfo=timezone.utc)


def test_retry_due_at_uses_validated_retry_delay() -> None:
    observed_at = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)

    assert retry_due_at(observed_at, 90) == datetime(2026, 5, 28, 12, 1, 30, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="retry_delay_seconds must be between 0 and 86400"):
        retry_due_at(observed_at, 86_401)


@pytest.mark.parametrize("value", [1, "300", 86_400])
def test_validate_retry_backoff_seconds_accepts_integer_like_bounds(value: object) -> None:
    assert validate_retry_backoff_seconds(value, field_name="initial_backoff_seconds") == int(value)


@pytest.mark.parametrize("value", [False, True, 0, 86_401, "bad"])
def test_validate_retry_backoff_seconds_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="initial_backoff_seconds must be"):
        validate_retry_backoff_seconds(value, field_name="initial_backoff_seconds")


@pytest.mark.parametrize("value", [1, "3", 100])
def test_validate_retry_count_accepts_integer_like_bounds(value: object) -> None:
    assert validate_retry_count(value) == int(value)


@pytest.mark.parametrize("value", [False, True, 0, 101, "bad"])
def test_validate_retry_count_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="max_retry_count must be"):
        validate_retry_count(value)


def test_validate_retry_count_supports_field_name_and_max_value() -> None:
    assert validate_retry_count("4", field_name="max_stalled_count", max_value=10) == 4
    with pytest.raises(ValueError, match="max_stalled_count must be between 1 and 10"):
        validate_retry_count(11, field_name="max_stalled_count", max_value=10)


def test_claim_has_expired_only_treats_datetime_before_now_as_expired() -> None:
    now = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)

    assert claim_has_expired(datetime(2026, 5, 28, 11, 59, tzinfo=timezone.utc), now)
    assert not claim_has_expired(datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc), now)
    assert not claim_has_expired(datetime(2026, 5, 28, 12, 1, tzinfo=timezone.utc), now)
    assert not claim_has_expired(None, now)
    assert not claim_has_expired("2026-05-28T11:59:00Z", now)
