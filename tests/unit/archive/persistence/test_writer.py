from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aichiver.archive.persistence import (
    CapturePersistenceError,
    insert_capture,
)
from aichiver.db.models import GetCapture
from aichiver.capture_identity import (
    CAPTURE_DURATION_MAX,
    CaptureIdParts,
    pack_capture_id,
)


class _ScalarResult:
    def __init__(self, value: int | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> int | None:
        return self._value


def _values() -> dict[str, object]:
    return {"url_id": 2, "artifact_id": 3, "content_type_code": 4, "http_status": 200}


def test_insert_capture_attempts_the_seed_once_without_waiting() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    db.execute.return_value = _ScalarResult(seed.capture_id)

    assert insert_capture(db, seed=seed, model=GetCapture, values=_values()) == seed.capture_id

    statement = db.execute.call_args.args[0]
    assert db.execute.call_count == 1
    assert "ON CONFLICT (id) DO NOTHING" in str(statement)
    assert "pg_try_advisory_xact_lock" in str(statement)
    assert statement.compile().params["id"] == seed.capture_id


def test_insert_capture_increments_only_duration_after_conflict() -> None:
    db = MagicMock(spec=Session)
    seed = CaptureIdParts(17, 0, 42)
    next_id = pack_capture_id(17, 0, 43)
    db.execute.side_effect = (_ScalarResult(None), _ScalarResult(next_id))

    assert insert_capture(db, seed=seed, model=GetCapture, values=_values()) == next_id

    first, second = (call.args[0].compile().params["id"] for call in db.execute.call_args_list)
    assert (first, second) == (seed.capture_id, next_id)


def test_insert_capture_never_swallows_a_non_pk_integrity_error() -> None:
    db = MagicMock(spec=Session)
    failure = IntegrityError("INSERT", {}, RuntimeError("check failed"))
    db.execute.side_effect = failure

    with pytest.raises(IntegrityError) as observed:
        insert_capture(db, seed=CaptureIdParts(17, 0, 42), model=GetCapture, values=_values())

    assert observed.value is failure
    assert db.execute.call_count == 1


def test_insert_capture_fails_instead_of_carrying_duration_overflow() -> None:
    db = MagicMock(spec=Session)
    db.execute.return_value = _ScalarResult(None)

    with pytest.raises(CapturePersistenceError, match="duration field is exhausted"):
        insert_capture(db, seed=CaptureIdParts(17, 0, CAPTURE_DURATION_MAX - 1), model=GetCapture, values=_values())

    assert db.execute.call_count == 2
