from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from aichiver.db.models import SweepState
from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.runtime.protocol.operations import ProcessUrlOperation
from aichiver.site_ai.runtime.recovery import (
    ProcessUrlSweepExpired,
    hold_process_url_rollover_fence,
    hold_process_url_sweep_fence,
)
from aichiver.time import decode_project_second


def test_rollover_fence_drains_old_transactions_and_rejects_late_workers(
    postgres_session_factory,
) -> None:
    with postgres_session_factory.begin() as db:
        db.add(
            SweepState(
                id=1,
                cursor=1,
                sweep_started_at=decode_project_second(100),
                fixed_tail=1,
                threshold_round=1_000_000,
                urgency_policy_version="fence-test-v1",
            )
        )

    operation = ProcessUrlOperation(
        FrontierSelection(
            url_id=1,
            sweep_started_at=100,
            last_processing_attempted_at=None,
            suppression_reason=None,
        )
    )
    old_worker = postgres_session_factory()
    rollover = postgres_session_factory()
    try:
        hold_process_url_sweep_fence(old_worker, operation)
        rollover.execute(text("SET LOCAL lock_timeout = '100ms'"))
        with pytest.raises(DBAPIError):
            hold_process_url_rollover_fence(rollover)
        rollover.rollback()

        old_worker.rollback()
        hold_process_url_rollover_fence(rollover)
        row = rollover.get(SweepState, 1)
        assert row is not None
        row.cursor = 0
        row.sweep_started_at = decode_project_second(101)
        rollover.commit()
    finally:
        rollover.close()
        old_worker.close()

    with postgres_session_factory() as late_worker:
        with pytest.raises(ProcessUrlSweepExpired, match="expired sweep"):
            hold_process_url_sweep_fence(late_worker, operation)
