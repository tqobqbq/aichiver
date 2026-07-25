"""SweepFrontier semantics: rounds, watermark, barrier, restart (design §4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.sweep_frontier import SweepFrontier, SweepItem, SweepOutcome
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    FullDomain,
    GetCapture,
    GetUrl,
    ReplayUrlkeyCaptureIndex,
    SchemeCode,
    SweepState,
)
from webarchiver.db.session import Base
from webarchiver.replay.urlkey_index import (
    ReplayUrlkeyIndexPersistenceError,
    upsert_replay_urlkey_capture_index,
)
from webarchiver.script_runtime.binding import (
    CaptureSettlementReceipt,
    capture_settlement_receipt,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture(autouse=True)
def _accept_fixture_artifact_bytes(monkeypatch):
    """Sweep fixtures model pack metadata without writing packfiles."""

    storage = SimpleNamespace(matches_content_identity=lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: storage,
    )


def _seed_urls(db, count: int, *, apex: str = "example.com") -> list[GetUrl]:
    if db.get(SchemeCode, 1) is None:
        db.add(SchemeCode(id=1, name="https"))
    apex_row = ApexDomain(apex_hostname=apex, route_script_id=0)
    db.add(apex_row)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex_row.id, subdomain=None)
    db.add(full_domain)
    db.flush()
    rows = [
        GetUrl(
            full_domain_id=full_domain.id,
            scheme_code=1,
            path=f"/page-{index}",
            original_url=f"https://{apex}/page-{index}",
        )
        for index in range(count)
    ]
    db.add_all(rows)
    db.commit()
    return rows


def _completed_failure(url_id: int, *, attempted_at: datetime | None = None) -> SweepOutcome:
    return SweepOutcome(
        url_id=url_id,
        attempted_at=attempted_at or datetime.now(UTC),
        error_kind="test_completion",
    )


def _seed_get_receipt(
    db,
    row: GetUrl,
) -> tuple[GetCapture, CaptureSettlementReceipt]:
    now = datetime.now(UTC)
    artifact_file = ArtifactFile(written_bytes=1)
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=1,
        content_hash="a" * 32,
    )
    db.add(artifact)
    db.flush()
    capture = GetCapture(
        url_id=row.id,
        script_id=0,
        artifact_id=artifact.id,
        artifact_processor_script_id=0,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        final_url=row.original_url,
        started_at=now,
        finished_at=now,
    )
    db.add(capture)
    db.flush()
    upsert_replay_urlkey_capture_index(
        db,
        capture_kind="get",
        capture_id=int(capture.id),
    )
    receipt = capture_settlement_receipt(
        db,
        capture_kind="get",
        capture_id=int(capture.id),
    )
    db.commit()
    return capture, receipt


def _drain_round(db, sweep: SweepFrontier) -> list[int]:
    """Select and complete every due URL in one round.

    next_url returns None once at each round boundary; absorb a single
    leading boundary tick so the drain observes exactly one full round.
    """
    selected: list[int] = []
    while True:
        row = sweep.next_url(db)
        if row is None:
            if selected:
                return selected
            row = sweep.next_url(db)
            if row is None:
                return selected
        selected.append(row.url_id)
        sweep.record_outcome(db, _completed_failure(row.url_id))


def test_selection_is_discovery_order_and_exhausts_before_none(db) -> None:
    rows = _seed_urls(db, 5)
    sweep = SweepFrontier(batch_size=2, flush_every=100)

    assert _drain_round(db, sweep) == [row.id for row in rows]


def test_failure_is_completion_for_the_round_and_retried_next_round(db) -> None:
    rows = _seed_urls(db, 2)
    sweep = SweepFrontier(batch_size=10, flush_every=1)

    first = sweep.next_url(db)
    sweep.record_outcome(
        db, SweepOutcome(url_id=first.url_id, attempted_at=datetime.now(UTC), error_kind="timeout")
    )
    second = sweep.next_url(db)
    sweep.record_outcome(db, _completed_failure(second.url_id))

    failed = db.get(GetUrl, rows[0].id)
    assert failed.last_error_kind == "timeout"
    assert failed.consecutive_failures == 1
    assert failed.last_attempted_at is not None
    assert failed.last_success_at is None

    # next round re-selects both, failure first (id order)
    assert _drain_round(db, sweep) == [rows[0].id, rows[1].id]
    db.refresh(failed)
    assert failed.consecutive_failures == 2


def test_success_outcome_stamps_capture_and_clears_failures(db) -> None:
    (row,) = _seed_urls(db, 1)
    row.consecutive_failures = 3
    row.last_error_kind = "timeout"
    db.commit()
    sweep = SweepFrontier(flush_every=1)
    capture, receipt = _seed_get_receipt(db, row)

    selected = sweep.next_url(db)
    sweep.record_outcome(
        db,
        SweepOutcome(
            url_id=selected.url_id,
            attempted_at=datetime.now(UTC),
            capture_id=int(capture.id),
            capture_receipt=receipt,
        ),
    )

    db.refresh(row)
    assert row.last_success_at is not None
    assert row.last_capture_id == capture.id
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0


def test_watermark_only_advances_past_settled_ids(db) -> None:
    rows = _seed_urls(db, 3)
    sweep = SweepFrontier(batch_size=10, flush_every=100)

    first = sweep.next_url(db)
    second = sweep.next_url(db)
    # complete the SECOND selection only: the watermark must stay below the
    # first (still outstanding) id even though a later id finished.
    sweep.record_outcome(db, _completed_failure(second.url_id))
    sweep.flush(db)

    state = db.get(SweepState, 1)
    assert state.cursor == first.url_id - 1

    # completing the first releases the watermark up to the scan frontier
    sweep.record_outcome(db, _completed_failure(first.url_id))
    sweep.flush(db)
    db.refresh(state)
    assert state.cursor >= second.url_id
    _ = rows


def test_round_barrier_holds_while_a_selection_is_outstanding(db) -> None:
    _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=100)

    outstanding = sweep.next_url(db)
    assert outstanding is not None
    # queue is empty but the selection has no outcome yet: no rollover allowed
    assert sweep.next_url(db) is None
    round_before = sweep.status()["round_number"]

    sweep.record_outcome(db, _completed_failure(outstanding.url_id))
    assert sweep.next_url(db) is None  # boundary tick: barrier lifted, round rolls over
    reselected = sweep.next_url(db)
    assert reselected is not None and reselected.url_id == outstanding.url_id
    assert sweep.status()["round_number"] == round_before + 1


def test_poll_distinguishes_item_barrier_round_wait_and_rollover(db, monkeypatch) -> None:
    _seed_urls(db, 1)
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        "webarchiver.application.sweep_frontier.time.monotonic",
        lambda: clock["now"],
    )
    sweep = SweepFrontier(flush_every=100, min_round_interval_seconds=10.0)

    selected = sweep.poll_next(db)
    assert selected.kind == "item"
    assert selected.item is not None
    assert sweep.poll_next(db).kind == "barrier"

    sweep.record_outcome(
        db,
        _completed_failure(selected.item.url_id),
    )
    waiting = sweep.poll_next(db)
    assert waiting.kind == "round_wait"
    assert waiting.wait_seconds == pytest.approx(10.0)

    clock["now"] += 10.0
    rollover = sweep.poll_next(db)
    assert rollover.kind == "rollover"
    assert rollover.completed_round_number == 1
    assert rollover.round_number == 2


def test_deferred_item_moves_to_fifo_tail_and_cycle_boundary_is_explicit(db) -> None:
    rows = _seed_urls(db, 3)
    sweep = SweepFrontier(batch_size=3, flush_every=100)

    first = sweep.poll_next(db)
    assert first.kind == "item" and first.item is not None
    sweep.defer_selected_to_back(
        db,
        first.item,
        SweepOutcome(
            url_id=first.item.url_id,
            attempted_at=datetime.now(UTC),
            durable=False,
        ),
    )

    attempted = {first.item.url_id}
    second = sweep.poll_next(db, exclude_url_ids=attempted)
    assert second.kind == "item" and second.item is not None
    assert second.item.url_id == rows[1].id
    sweep.defer_selected_to_back(
        db,
        second.item,
        SweepOutcome(
            url_id=second.item.url_id,
            attempted_at=datetime.now(UTC),
            durable=False,
        ),
    )
    attempted.add(second.item.url_id)

    third = sweep.poll_next(db, exclude_url_ids=attempted)
    assert third.kind == "item" and third.item is not None
    assert third.item.url_id == rows[2].id
    sweep.defer_selected_to_back(
        db,
        third.item,
        SweepOutcome(
            url_id=third.item.url_id,
            attempted_at=datetime.now(UTC),
            durable=False,
        ),
    )
    attempted.add(third.item.url_id)

    assert sweep.poll_next(db, exclude_url_ids=attempted).kind == "queue_cycle"

    # A complete all-deferred rotation restores the FIFO's original order for
    # the next admission cycle.
    retried = sweep.poll_next(db)
    assert retried.kind == "item" and retried.item is not None
    assert retried.item.url_id == rows[0].id


def test_deferred_enqueue_precedes_flush_watermark_calculation(db) -> None:
    (row,) = _seed_urls(db, 1)
    sweep = SweepFrontier(batch_size=1, flush_every=1)
    selected = sweep.poll_next(db)
    assert selected.kind == "item" and selected.item is not None

    sweep.defer_selected_to_back(
        db,
        selected.item,
        SweepOutcome(
            url_id=selected.item.url_id,
            attempted_at=datetime.now(UTC),
            durable=False,
        ),
    )

    state = db.get(SweepState, 1)
    assert state.cursor == row.id - 1
    assert db.get(GetUrl, row.id).last_attempted_at is None
    assert sweep.status()["queue_size"] == 1


def test_non_durable_result_cannot_settle_without_fifo_deferral(db) -> None:
    _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=100)
    selected = sweep.next_url(db)
    assert selected is not None

    with pytest.raises(ValueError, match="must be deferred"):
        sweep.record_outcome(
            db,
            SweepOutcome(
                url_id=selected.url_id,
                attempted_at=datetime.now(UTC),
                durable=False,
            ),
        )

    assert sweep.status()["selected_count"] == 1


def test_round_tail_defers_urls_inserted_mid_round(db) -> None:
    rows = _seed_urls(db, 2)
    sweep = SweepFrontier(batch_size=1, flush_every=100)

    first = sweep.poll_next(db)
    assert first.kind == "item" and first.item is not None
    sweep.record_outcome(
        db,
        _completed_failure(first.item.url_id),
    )

    added = GetUrl(
        full_domain_id=rows[0].full_domain_id,
        scheme_code=1,
        path="/inserted-mid-round",
        original_url="https://example.com/inserted-mid-round",
    )
    db.add(added)
    db.commit()

    current_round: list[int] = [first.item.url_id]
    while True:
        poll = sweep.poll_next(db)
        if poll.kind == "item":
            assert poll.item is not None
            current_round.append(poll.item.url_id)
            sweep.record_outcome(
                db,
                _completed_failure(poll.item.url_id),
            )
            continue
        if poll.kind == "rollover":
            break
        assert poll.kind != "barrier"

    assert current_round == [row.id for row in rows]
    assert added.id not in current_round

    next_round: list[int] = []
    while len(next_round) < 3:
        poll = sweep.poll_next(db)
        assert poll.kind == "item"
        assert poll.item is not None
        next_round.append(poll.item.url_id)
        sweep.record_outcome(
            db,
            _completed_failure(poll.item.url_id),
        )
    assert next_round == [rows[0].id, rows[1].id, added.id]


def test_fast_lane_selection_joins_barrier_and_is_not_selected_twice(db) -> None:
    rows = _seed_urls(db, 2)
    apex = db.query(ApexDomain).one()
    sweep = SweepFrontier(batch_size=10, flush_every=100)
    fast = SweepItem(
        url_id=rows[1].id,
        url=rows[1].original_url,
        apex_id=apex.id,
        apex_key=apex.apex_hostname,
    )

    registered = sweep.register_fast_lane(db, fast)
    assert registered is not None and registered.kind == "item"
    assert sweep.register_fast_lane(db, fast) is None

    ordinary = sweep.poll_next(db)
    assert ordinary.kind == "item"
    assert ordinary.item is not None and ordinary.item.url_id == rows[0].id
    sweep.record_outcome(
        db,
        _completed_failure(ordinary.item.url_id),
    )
    assert sweep.poll_next(db).kind == "barrier"

    sweep.record_outcome(
        db,
        _completed_failure(fast.url_id),
    )
    assert sweep.poll_next(db).kind == "rollover"


def test_fast_lane_rejects_a_cursor_settled_reuse_without_attempt_timestamp(db) -> None:
    rows = _seed_urls(db, 2)
    apex = db.query(ApexDomain).one()
    sweep = SweepFrontier(batch_size=2, flush_every=100)
    selected = sweep.next_url(db)
    assert selected is not None and selected.url_id == rows[0].id
    capture, receipt = _seed_get_receipt(db, rows[0])

    # A verified existing Capture is a durable round outcome, but it must not
    # move the capture's historical success timestamp merely to suppress a
    # duplicate notification.
    sweep.record_outcome(
        db,
        SweepOutcome(
            url_id=selected.url_id,
            attempted_at=datetime.now(UTC),
            capture_id=int(capture.id),
            write_url_state=False,
            capture_receipt=receipt,
        ),
    )
    sweep.flush(db)
    assert db.get(SweepState, 1).cursor == rows[0].id
    assert db.get(GetUrl, rows[0].id).last_attempted_at is None

    repeated = SweepItem(
        url_id=rows[0].id,
        url=rows[0].original_url,
        apex_id=apex.id,
        apex_key=apex.apex_hostname,
    )
    assert sweep.register_fast_lane(db, repeated) is None


def test_restart_rescans_from_watermark_with_bounded_reattempt(db) -> None:
    rows = _seed_urls(db, 4)
    sweep = SweepFrontier(batch_size=10, flush_every=2)

    for _ in range(2):  # two outcomes -> one flush -> watermark at rows[1]
        row = sweep.next_url(db)
        sweep.record_outcome(db, _completed_failure(row.url_id))
    third = sweep.next_url(db)
    assert third.url_id == rows[2].id  # selected but its outcome dies with the process

    restarted = SweepFrontier(batch_size=10, flush_every=100)
    resumed = restarted.next_url(db)
    # rescan starts after the persisted watermark; rows[2] is re-attempted
    # (at-least-once), rows[0..1] are not (already stamped this round).
    assert resumed.url_id == rows[2].id


def test_suppressed_deleted_and_paused_apex_rows_are_skipped(db) -> None:
    rows = _seed_urls(db, 3)
    rows[0].suppression_reason = "operator-suppressed"
    rows[1].is_deleted = True
    db.commit()
    sweep = SweepFrontier()

    assert _drain_round(db, sweep) == [rows[2].id]

    apex = db.query(ApexDomain).one()
    apex.status = "paused"
    db.commit()
    assert _drain_round(db, SweepFrontier()) == []


def test_watermark_passes_skipped_rows_at_table_tail(db) -> None:
    rows = _seed_urls(db, 2)
    # row 2 was already attempted this round (e.g. via the fast lane): the
    # sweep skips it, parks the scan at the table tail, and the flush must
    # advance the cursor past the skipped row.
    sweep = SweepFrontier(batch_size=1, flush_every=100)
    first = sweep.next_url(db)  # loads state, stamps sweep_started_at
    rows[1].last_attempted_at = datetime.now(UTC)
    db.commit()
    assert first.url_id == rows[0].id

    assert sweep.next_url(db) is None  # barrier: first is outstanding; scan parks at tail
    sweep.record_outcome(db, _completed_failure(first.url_id))
    sweep.flush(db)

    assert sweep.status()["watermark"] == rows[-1].id
    assert db.get(SweepState, 1).cursor == rows[-1].id


def test_status_and_clear_reset_process_local_state(db) -> None:
    _seed_urls(db, 1)
    sweep = SweepFrontier(batch_size=7, flush_every=9)
    sweep.next_url(db)

    status = sweep.status()
    assert status["profile"] == "sweep-frontier-status-v1"
    assert status["source"] == "process_local_memory"
    assert status["selected_count"] == 1
    assert status["batch_size"] == 7
    assert status["flush_every"] == 9

    sweep.clear()
    cleared = sweep.status()
    assert cleared["selected_count"] == 0
    assert cleared["queue_size"] == 0


def test_constructor_rejects_non_positive_tuning() -> None:
    with pytest.raises(ValueError):
        SweepFrontier(batch_size=0)
    with pytest.raises(ValueError):
        SweepFrontier(flush_every=0)
    with pytest.raises(ValueError):
        SweepFrontier(flush_interval_seconds=0)


def test_outcome_age_triggers_flush_before_count_cap(db, monkeypatch) -> None:
    """Design §7: 攒批 flush 由条数/时间双上限触发."""
    rows = _seed_urls(db, 2)
    sweep = SweepFrontier(batch_size=10, flush_every=100, flush_interval_seconds=15.0)
    clock = {"now": 1000.0}
    monkeypatch.setattr("webarchiver.application.sweep_frontier.time.monotonic", lambda: clock["now"])

    first = sweep.next_url(db)
    sweep.record_outcome(db, _completed_failure(first.url_id))
    assert sweep.status()["unflushed_outcomes"] == 1  # count cap far away, age young

    clock["now"] += 20.0
    second = sweep.next_url(db)
    sweep.record_outcome(db, _completed_failure(second.url_id))
    assert sweep.status()["unflushed_outcomes"] == 0  # age cap flushed both
    assert db.get(GetUrl, rows[0].id).last_attempted_at is not None


def test_failed_flush_commit_keeps_outcomes_buffered_and_watermark_honest(db, monkeypatch) -> None:
    """A dropped commit must not lose the batch or advance the watermark:
    the outcomes re-run verbatim on the next flush."""
    rows = _seed_urls(db, 1)
    sweep = SweepFrontier(batch_size=10, flush_every=100)
    item = sweep.next_url(db)
    sweep.record_outcome(db, _completed_failure(item.url_id))
    watermark_before = sweep.status()["watermark"]

    original_commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("connection lost")))
    with pytest.raises(RuntimeError):
        sweep.flush(db)

    assert sweep.status()["unflushed_outcomes"] == 1
    assert sweep.status()["watermark"] == watermark_before

    monkeypatch.setattr(db, "commit", original_commit)
    assert sweep.flush(db) == 1
    assert db.get(GetUrl, rows[0].id).last_attempted_at is not None
    assert db.get(SweepState, 1).cursor == rows[0].id


def test_durable_success_and_reuse_require_a_matching_get_receipt(db) -> None:
    rows = _seed_urls(db, 2)
    capture, receipt = _seed_get_receipt(db, rows[0])
    now = datetime.now(UTC)

    with pytest.raises(ValueError, match="requires a GET capture"):
        SweepOutcome(url_id=rows[0].id, attempted_at=now)
    with pytest.raises(ValueError, match="typed settlement receipt"):
        SweepOutcome(
            url_id=rows[0].id,
            attempted_at=now,
            capture_id=int(capture.id),
        )
    with pytest.raises(ValueError, match="do not match"):
        SweepOutcome(
            url_id=rows[1].id,
            attempted_at=now,
            capture_id=int(capture.id) + 1,
            capture_receipt=receipt,
        )
    with pytest.raises(ValueError, match="requires a GET capture"):
        SweepOutcome(
            url_id=rows[0].id,
            attempted_at=now,
            error_kind="challenge_blocked",
            write_url_state=False,
        )


@pytest.mark.parametrize("mutation", ["capture_soft_delete", "replay_change"])
def test_capture_proof_failure_preserves_outcome_and_blocks_cursor(
    db,
    mutation: str,
) -> None:
    (row,) = _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=100)
    selected = sweep.next_url(db)
    capture, receipt = _seed_get_receipt(db, row)
    sweep.record_outcome(
        db,
        SweepOutcome(
            url_id=selected.url_id,
            attempted_at=datetime.now(UTC),
            capture_id=int(capture.id),
            capture_receipt=receipt,
        ),
    )
    watermark_before = sweep.status()["watermark"]

    if mutation == "capture_soft_delete":
        capture.is_deleted = True
    else:
        replay = (
            db.query(ReplayUrlkeyCaptureIndex)
            .filter(
                ReplayUrlkeyCaptureIndex.capture_kind == "get",
                ReplayUrlkeyCaptureIndex.capture_id == capture.id,
            )
            .one()
        )
        replay.digest = "f" * 64

    with pytest.raises(ReplayUrlkeyIndexPersistenceError):
        sweep.flush(db)

    assert sweep.status()["unflushed_outcomes"] == 1
    assert sweep.status()["watermark"] == watermark_before
    assert db.get(SweepState, 1).cursor == watermark_before
    assert db.get(GetUrl, row.id).last_attempted_at is None


def test_commit_ack_loss_replays_failure_batch_idempotently(db, monkeypatch) -> None:
    (row,) = _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=100)
    selected = sweep.next_url(db)
    attempted_at = datetime.now(UTC)
    sweep.record_outcome(
        db,
        SweepOutcome(
            url_id=selected.url_id,
            attempted_at=attempted_at,
            error_kind="timeout",
        ),
    )
    watermark_before = sweep.status()["watermark"]
    real_commit = db.commit

    def committed_then_lost_ack() -> None:
        real_commit()
        raise RuntimeError("commit acknowledgement lost")

    monkeypatch.setattr(db, "commit", committed_then_lost_ack)
    with pytest.raises(RuntimeError, match="acknowledgement lost"):
        sweep.flush(db)

    assert sweep.status()["unflushed_outcomes"] == 1
    assert sweep.status()["watermark"] == watermark_before
    db.expire_all()
    assert db.get(GetUrl, row.id).consecutive_failures == 1
    assert db.get(SweepState, 1).cursor == row.id

    monkeypatch.setattr(db, "commit", real_commit)
    assert sweep.flush(db) == 1
    db.expire_all()
    settled = db.get(GetUrl, row.id)
    assert settled.consecutive_failures == 1
    assert settled.last_error_kind == "timeout"


def test_stale_outcome_cannot_overwrite_newer_url_state(db) -> None:
    (row,) = _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=100)
    selected = sweep.next_url(db)
    newer_at = datetime.now(UTC)
    older_at = newer_at - timedelta(days=1)
    sweep.record_outcome(
        db,
        SweepOutcome(
            url_id=selected.url_id,
            attempted_at=older_at,
            error_kind="stale-timeout",
        ),
    )

    row.last_attempted_at = newer_at
    row.last_http_status = 503
    row.last_error_kind = "newer-error"
    row.consecutive_failures = 7
    db.commit()

    assert sweep.flush(db) == 1
    db.expire_all()
    current = db.get(GetUrl, row.id)
    assert current.last_attempted_at.replace(tzinfo=UTC) == newer_at
    assert current.last_http_status == 503
    assert current.last_error_kind == "newer-error"
    assert current.consecutive_failures == 7


def test_rollover_commit_ack_loss_reloads_durable_round_state(db, monkeypatch) -> None:
    (row,) = _seed_urls(db, 1)
    sweep = SweepFrontier(flush_every=1)
    selected = sweep.next_url(db)
    sweep.record_outcome(db, _completed_failure(selected.url_id))
    real_commit = db.commit

    def committed_then_lost_ack() -> None:
        real_commit()
        raise RuntimeError("rollover commit acknowledgement lost")

    monkeypatch.setattr(db, "commit", committed_then_lost_ack)
    with pytest.raises(RuntimeError, match="acknowledgement lost"):
        sweep.poll_next(db)

    state = db.get(SweepState, 1)
    status = sweep.status()
    assert state.round_number == status["round_number"] == 2
    assert state.cursor == status["watermark"] == 0
    assert status["queue_size"] == 0
    assert status["selected_count"] == 0
    assert status["unflushed_outcomes"] == 0

    monkeypatch.setattr(db, "commit", real_commit)
    retried = sweep.next_url(db)
    assert retried is not None and retried.url_id == row.id
