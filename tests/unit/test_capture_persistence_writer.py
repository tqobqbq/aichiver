from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from webarchiver.capture.persistence import (
    CaptureInsertResult,
    CapturePersistenceError,
    CaptureWriteIntent,
    CaptureWriteReceipt,
    insert_capture,
    record_get_capture_summary,
)
from webarchiver.capture_identity import (
    CAPTURE_DURATION_MAX,
    CaptureIdParts,
    capture_finished_at,
    pack_capture_id,
)
from webarchiver.time import PROJECT_EPOCH_UTC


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


def test_insert_capture_has_one_round_trip_without_conflict() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    db.execute.return_value = _ScalarResult(seed.capture_id)

    result = insert_capture(db, seed=seed, intent=_intent())

    assert result == CaptureInsertResult(seed.capture_id, 17, 42, 0)
    db.execute.assert_called_once()
    statement = db.execute.call_args.args[0]
    assert "ON CONFLICT (id) DO NOTHING" in str(statement)
    assert statement.compile().params["id"] == seed.capture_id


def test_insert_capture_increments_only_duration_after_conflict() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    next_id = pack_capture_id(17, 0, 43)
    db.execute.side_effect = (_ScalarResult(None), _ScalarResult(next_id))

    result = insert_capture(db, seed=seed, intent=_intent())

    assert result.capture_id == next_id
    assert result.expected_finished_project_second == 17
    assert result.initial_duration_tick == 42
    assert result.collision_count == 1
    first, second = (call.args[0] for call in db.execute.call_args_list)
    assert first.compile().params["id"] == seed.capture_id
    assert second.compile().params["id"] == next_id


def test_insert_capture_never_swallows_a_non_pk_integrity_error() -> None:
    db = MagicMock(spec=Session)
    failure = IntegrityError("INSERT", {}, RuntimeError("check failed"))
    db.execute.side_effect = failure

    with pytest.raises(IntegrityError) as observed:
        insert_capture(db, seed=CaptureIdParts(17, 0, 42), intent=_intent())

    assert observed.value is failure
    db.execute.assert_called_once()


def test_insert_capture_fails_instead_of_carrying_duration_overflow() -> None:
    db = MagicMock(spec=Session)
    db.execute.return_value = _ScalarResult(None)

    with pytest.raises(OverflowError, match="duration field is exhausted"):
        insert_capture(
            db,
            seed=CaptureIdParts(17, 0, CAPTURE_DURATION_MAX),
            intent=_intent(),
        )

    db.execute.assert_called_once()


def test_get_capture_summary_updates_id_and_status_with_one_shared_guard() -> None:
    db = MagicMock(spec=Session)
    db.execute.return_value.rowcount = 1

    record_get_capture_summary(
        db,
        url_id=7,
        capture_id=pack_capture_id(17, 0, 42),
        http_status=204,
    )

    db.execute.assert_called_once()
    statement = db.execute.call_args.args[0]
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert sql.count("get_url_states.last_capture_id IS NULL") == 2
    assert sql.count("get_url_states.last_capture_id <") == 2
    assert "ELSE get_url_states.last_capture_id END" in sql
    assert "ELSE get_url_states.last_http_status END" in sql
    assert 7 in compiled.params.values()
    assert pack_capture_id(17, 0, 42) in compiled.params.values()
    assert 204 in compiled.params.values()


@pytest.mark.parametrize("rowcount", (None, 0, 2))
def test_get_capture_summary_fails_closed_unless_exactly_one_state_row_matches(
    rowcount: int | None,
) -> None:
    db = MagicMock(spec=Session)
    db.execute.return_value.rowcount = rowcount

    with pytest.raises(
        CapturePersistenceError,
        match="state row is missing or ambiguous",
    ):
        record_get_capture_summary(
            db,
            url_id=7,
            capture_id=pack_capture_id(17, 0, 42),
            http_status=None,
        )

    db.execute.assert_called_once()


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
