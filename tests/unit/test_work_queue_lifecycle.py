from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from webarchiver.application.work_queue_lifecycle import (
    ClaimToken,
    apply_claim,
    apply_claim_completion,
    apply_claim_renewal,
    apply_stale_claim_reclaim,
    claim_expires_at,
    claim_has_expired,
    claim_metadata_json,
    claim_metadata_snapshot,
    claim_token_hash,
    claim_token_hash_prefix,
    claim_token_hash_prefix_from_hash,
    claim_token_matches,
    issue_claim_token,
    row_claim_count,
    retry_due_at,
    validate_active_claim,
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


def test_apply_claim_sets_hash_only_claim_state_and_metadata() -> None:
    claimed_at = datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc)
    expires_at = datetime(2026, 5, 28, 12, 5, tzinfo=timezone.utc)
    token = ClaimToken(
        token="returned-once-token",
        token_hash=claim_token_hash("returned-once-token"),
        token_hash_prefix=claim_token_hash("returned-once-token")[:16],
    )
    row = SimpleNamespace(request_status="pending", claim_count=2)

    claim = apply_claim(
        row,
        worker_id="worker-a",
        claimed_at=claimed_at,
        claim_expires_at=expires_at,
        claim_token=token,
    )

    assert claim.token == "returned-once-token"
    assert claim.token_hash == token.token_hash
    assert claim.token_hash_prefix == token.token_hash_prefix
    assert claim.claim_count == 3
    assert row.request_status == "claimed"
    assert row.claimed_by_worker == "worker-a"
    assert row.claimed_at == claimed_at
    assert row.claim_expires_at == expires_at
    assert row.claim_token_hash == token.token_hash
    assert row.claim_token_hash_prefix == token.token_hash_prefix
    assert row.claim_count == 3
    assert row_claim_count(row) == 3
    assert claim_metadata_json(
        profile="claim-profile-v1",
        worker_id="worker-a",
        claimed_at=claimed_at,
        claim_expires_at=expires_at,
        visibility_timeout_seconds=300,
        claim_token_hash_prefix=token.token_hash_prefix,
        claim_count=3,
        execution_policy={"launch_crawler": False},
    ) == {
        "profile": "claim-profile-v1",
        "worker_id": "worker-a",
        "claimed_at": "2026-05-28T12:00:00+00:00",
        "claim_expires_at": "2026-05-28T12:05:00+00:00",
        "visibility_timeout_seconds": 300,
        "claim_token_hash_prefix": token.token_hash_prefix,
        "claim_count": 3,
        "execution_policy": {"launch_crawler": False},
    }


def test_validate_active_claim_reports_reusable_guard_results() -> None:
    claim_hash = claim_token_hash("claim-token")
    row = SimpleNamespace(
        request_status="claimed",
        claimed_by_worker="worker-a",
        claim_expires_at=datetime(2026, 5, 28, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_hash,
        claim_token_hash_prefix=claim_hash[:16],
    )

    valid = validate_active_claim(
        row,
        worker_id="worker-a",
        claim_token="claim-token",
        now=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        inactive_result="not_renewable",
    )

    assert valid.ok
    assert valid.result is None
    assert valid.claim_token_hash_prefix == claim_hash[:16]
    assert valid.claim_expires_at_or(datetime(2026, 5, 28, 12, 1, tzinfo=timezone.utc)) == row.claim_expires_at

    row.claimed_by_worker = "worker-b"
    mismatch = validate_active_claim(
        row,
        worker_id="worker-a",
        claim_token="claim-token",
        now=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        inactive_result="not_renewable",
    )
    assert not mismatch.ok
    assert mismatch.result == "worker_mismatch"

    row.claimed_by_worker = "worker-a"
    expired = validate_active_claim(
        row,
        worker_id="worker-a",
        claim_token="claim-token",
        now=datetime(2026, 5, 28, 12, 6, tzinfo=timezone.utc),
        inactive_result="not_renewable",
    )
    assert expired.result == "claim_expired"

    row.claim_expires_at = datetime(2026, 5, 28, 12, 5, tzinfo=timezone.utc)
    token_mismatch = validate_active_claim(
        row,
        worker_id="worker-a",
        claim_token="wrong-token",
        now=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        inactive_result="not_renewable",
    )
    assert token_mismatch.result == "claim_token_mismatch"

    row.request_status = "pending"
    inactive = validate_active_claim(
        row,
        worker_id="worker-a",
        claim_token="claim-token",
        now=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        inactive_result="not_renewable",
    )
    assert inactive.result == "not_renewable"


def test_apply_claim_renewal_snapshots_previous_claim_and_extends_expiry() -> None:
    old_expires_at = datetime(2026, 5, 28, 12, 5, tzinfo=timezone.utc)
    renewed_at = datetime(2026, 5, 28, 12, 2, tzinfo=timezone.utc)
    new_expires_at = datetime(2026, 5, 28, 12, 7, tzinfo=timezone.utc)
    row = SimpleNamespace(
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=old_expires_at,
        claim_token_hash_prefix="abc123",
        claim_count=4,
        claim_json={"previous": True},
    )

    previous_claim = apply_claim_renewal(
        row,
        profile="renew-profile-v1",
        worker_id="worker-a",
        renewed_at=renewed_at,
        claim_expires_at=new_expires_at,
        visibility_timeout_seconds=300,
        claim_token_hash_prefix="abc123",
        execution_policy={"launch_crawler": False},
    )

    assert row.claim_expires_at == new_expires_at
    assert previous_claim == {
        "claimed_by_worker": "worker-a",
        "claimed_at": "2026-05-28T12:00:00+00:00",
        "claim_expires_at": "2026-05-28T12:05:00+00:00",
        "claim_token_hash_prefix": "abc123",
        "claim_count": 4,
    }
    assert row.claim_json == {
        "profile": "renew-profile-v1",
        "worker_id": "worker-a",
        "renewed_at": "2026-05-28T12:02:00+00:00",
        "previous_claim": previous_claim,
        "claim_expires_at": "2026-05-28T12:07:00+00:00",
        "visibility_timeout_seconds": 300,
        "claim_token_hash_prefix": "abc123",
        "claim_count": 4,
        "execution_policy": {"launch_crawler": False},
    }


def test_apply_stale_claim_reclaim_clears_claim_and_dead_letters_at_limit() -> None:
    row = SimpleNamespace(
        request_status="claimed",
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 28, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 28, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="secret-hash",
        claim_token_hash_prefix="secret-hash"[:16],
        claim_count=3,
    )

    reclaim = apply_stale_claim_reclaim(row, max_stalled_count=3)

    assert reclaim.dead_letter is True
    assert reclaim.request_status == "failed"
    assert reclaim.reclaim_action == "dead_letter_failed"
    assert reclaim.previous_claim == {
        "claimed_by_worker": "lost-worker",
        "claimed_at": "2026-05-28T12:00:00+00:00",
        "claim_expires_at": "2026-05-28T12:05:00+00:00",
        "claim_token_hash_prefix": "secret-hash"[:16],
        "claim_count": 3,
    }
    assert row.request_status == "failed"
    assert row.claimed_by_worker is None
    assert row.claimed_at is None
    assert row.claim_expires_at is None
    assert row.claim_token_hash is None
    assert row.claim_token_hash_prefix is None


def test_apply_claim_completion_sets_terminal_metadata_without_clearing_claim() -> None:
    completed_at = datetime(2026, 5, 28, 12, 10, tzinfo=timezone.utc)
    row = SimpleNamespace(
        request_status="claimed",
        claimed_by_worker="worker-a",
        claim_count=True,
    )

    assert row_claim_count(row) == 0
    assert claim_metadata_snapshot(row)["claim_count"] == 0

    apply_claim_completion(
        row,
        completion_status="completed",
        completed_at=completed_at,
        completion_json={"profile": "completion-v1"},
    )

    assert row.request_status == "completed"
    assert row.completed_at == completed_at
    assert row.completion_status == "completed"
    assert row.completion_json == {"profile": "completion-v1"}
    assert row.claimed_by_worker == "worker-a"
