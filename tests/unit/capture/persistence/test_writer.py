from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aichiver.capture.persistence import (
    CaptureInsertResult,
    CapturePersistenceError,
    CaptureWriteIntent,
    CaptureWriteReceipt,
    insert_capture,
)
from aichiver.capture_identity import (
    CAPTURE_DURATION_MAX,
    CaptureIdParts,
    capture_finished_at,
    pack_capture_id,
)
from aichiver.time import PROJECT_EPOCH_UTC


class _ScalarResult:
    def __init__(self, value: int | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> int | None:
        return self._value


def _intent() -> CaptureWriteIntent:
    return CaptureWriteIntent(
        capture_kind="get",
        url_id=2,
        response_artifact_id=3,
        content_type_code=4,
        http_status=200,
    )


def test_insert_get_capture_locks_state_before_insert() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    db.execute.side_effect = (_ScalarResult(2), _ScalarResult(seed.capture_id))

    result = insert_capture(db, seed=seed, intent=_intent())

    assert result == CaptureInsertResult(seed.capture_id, 17, 42, 0)
    assert db.execute.call_count == 2
    lock_statement, insert_statement = (call.args[0] for call in db.execute.call_args_list)
    assert "FOR UPDATE" in str(lock_statement)
    assert "get_url_states" in str(lock_statement)
    assert "ON CONFLICT (id) DO NOTHING" in str(insert_statement)
    assert insert_statement.compile().params["id"] == seed.capture_id


def test_insert_get_capture_fails_closed_when_state_row_is_missing() -> None:
    db = MagicMock(spec=Session)
    db.execute.return_value = _ScalarResult(None)

    with pytest.raises(CapturePersistenceError, match="state row is missing"):
        insert_capture(db, seed=CaptureIdParts(17, 0, 42), intent=_intent())

    db.execute.assert_called_once()
    assert "FOR UPDATE" in str(db.execute.call_args.args[0])


def test_insert_capture_increments_only_duration_after_conflict() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    next_id = pack_capture_id(17, 0, 43)
    db.execute.side_effect = (
        _ScalarResult(2),
        _ScalarResult(None),
        _ScalarResult(next_id),
    )

    result = insert_capture(db, seed=seed, intent=_intent())

    assert result.capture_id == next_id
    assert result.expected_finished_project_second == 17
    assert result.initial_duration_tick == 42
    assert result.collision_count == 1
    first_insert, second_insert = (
        call.args[0] for call in db.execute.call_args_list[1:]
    )
    assert first_insert.compile().params["id"] == seed.capture_id
    assert second_insert.compile().params["id"] == next_id


def test_insert_capture_never_swallows_a_non_pk_integrity_error() -> None:
    db = MagicMock(spec=Session)
    failure = IntegrityError("INSERT", {}, RuntimeError("check failed"))
    db.execute.side_effect = (_ScalarResult(2), failure)

    with pytest.raises(IntegrityError) as observed:
        insert_capture(db, seed=CaptureIdParts(17, 0, 42), intent=_intent())

    assert observed.value is failure
    assert db.execute.call_count == 2


def test_insert_capture_fails_instead_of_carrying_duration_overflow() -> None:
    db = MagicMock(spec=Session)
    db.execute.side_effect = (_ScalarResult(2), _ScalarResult(None))

    with pytest.raises(OverflowError, match="duration field is exhausted"):
        insert_capture(
            db,
            seed=CaptureIdParts(17, 0, CAPTURE_DURATION_MAX),
            intent=_intent(),
        )

    assert db.execute.call_count == 2


def test_result_proof_retains_expected_finish_second_and_measured_tick() -> None:
    capture_id = pack_capture_id(17, 0, 43)

    with pytest.raises(ValueError, match="finish second"):
        CaptureInsertResult(capture_id, 18, 42, 1)
    with pytest.raises(ValueError, match="collision count"):
        CaptureInsertResult(capture_id, 17, 44, 1)

    result = CaptureInsertResult(capture_id, 17, 42, 1)
    receipt = CaptureWriteReceipt(result, _intent(), "HTTPS://EXAMPLE.COM:443/a")
    assert receipt.expected_url == "https://example.com/a"
    assert capture_finished_at(result.capture_id) == PROJECT_EPOCH_UTC + timedelta(
        seconds=17
    )


def test_write_intent_rejects_noncanonical_final_url_override() -> None:
    with pytest.raises(ValueError, match="canonical URL"):
        CaptureWriteIntent(
            capture_kind="get",
            url_id=2,
            response_artifact_id=3,
            content_type_code=4,
            final_url_override="HTTPS://EXAMPLE.COM:443/final",
        )
