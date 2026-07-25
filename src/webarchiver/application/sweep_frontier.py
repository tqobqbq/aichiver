"""Sweep frontier: round-robin cursor scan over ``get_urls``.

Scheduling model (docs/2026-07-10-get-post-split-and-sweep-frontier-design.md §4):

- Discovery order. Batches are read at ``id > scan_id`` in id order; there is
  no priority ordering. ``topic_score`` gates admission at discovery time, not
  selection here.
- Rounds. A row is due when ``last_attempted_at`` is NULL or predates
  ``sweep_started_at``. Failure also stamps ``last_attempted_at`` — a failed
  URL is done for this round and naturally retried next round. Each process
  snapshots the maximum URL id at round start, so concurrent inserts join the
  next round instead of extending this one forever.
- Two positions, two meanings. The in-memory ``scan_id`` is the read frontier
  and may run ahead. The persisted ``cursor`` is the completion watermark: it
  only advances, inside the same transaction as the outcome flush, once every
  selected id at or below it has its outcome recorded. Restart rescans from
  the watermark; re-attempts are bounded by one flush window.
- Round barrier. A new round starts only after the queue is drained, no
  selection is outstanding, and outcomes are flushed — otherwise leftover
  in-flight items would be misread against the new ``sweep_started_at``.

The process-local queue is a real FIFO ``deque`` of plain ``SweepItem`` values
(never ORM instances), so items may cross thread boundaries; each worker
records its outcome with its own session.  A rate-limit deferral moves the
selected item to the back of this same queue without stamping ``get_urls``.
Single crawl process per database: mutual exclusion lives in this object's
lock, not in row leases.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import AbstractSet, Literal

from sqlalchemy import bindparam, func, text, update
from sqlalchemy.orm import Session
from threading import RLock

from webarchiver.db.models import ApexDomain, FullDomain, GetUrl, SweepState
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.binding import (
    CaptureSettlementReceipt,
    verify_capture_settlement_receipts,
)


@dataclass(frozen=True, slots=True)
class SweepItem:
    """One selected URL, detached from any session.

    ``apex_id`` is the durable fixed-window admission key. ``apex_key`` keeps
    the parsed hostname as compatibility/diagnostic data; scheduling decisions
    do not use it.
    """

    url_id: int
    url: str
    apex_id: int
    topic_score: int | None = None
    apex_key: str = ""
    feedback_attempt_id: int | None = None


@dataclass(frozen=True, slots=True)
class SweepPoll:
    """One explicit coordinator observation of the sweep state.

    ``next_url`` historically collapsed every non-item state to ``None``.
    Coordinators need the distinction to avoid mistaking an outstanding-item
    barrier for a completed round, and to combine the sweep's minimum-round
    delay with limiter and active-plan wakeups without inspecting ``status``.
    """

    kind: Literal["item", "barrier", "queue_cycle", "round_wait", "rollover"]
    round_number: int
    item: SweepItem | None = None
    completed_round_number: int | None = None
    wait_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class SweepOutcome:
    """One completed attempt, buffered until the next flush.

    ``durable=False`` is reserved for
    :meth:`SweepFrontier.defer_selected_to_back`: an unverified result must
    remain pending in the FIFO and must never settle a completion watermark.
    """

    url_id: int
    attempted_at: datetime
    error_kind: str | None = None
    http_status: int | None = None
    capture_id: int | None = None
    durable: bool = True
    write_url_state: bool = True
    capture_receipt: CaptureSettlementReceipt | None = None

    def __post_init__(self) -> None:
        capture_id = _positive_int(self.capture_id)
        receipt = self.capture_receipt
        requires_capture = self.durable and (
            self.error_kind is None or not self.write_url_state
        )
        if self.capture_id is not None and capture_id is None:
            raise ValueError("capture_id must be a positive integer")
        if requires_capture and capture_id is None:
            raise ValueError("a durable successful or reuse outcome requires a GET capture")
        if capture_id is not None or receipt is not None:
            if not isinstance(receipt, CaptureSettlementReceipt):
                raise ValueError("a capture outcome requires a typed settlement receipt")
            identity = receipt.capture
            if identity.capture_kind != "get" or identity.capture_id != capture_id:
                raise ValueError("Sweep outcome and GET Capture receipt do not match")


_GET_URLS = GetUrl.__table__

# Core-table statements: executemany-safe (no ORM bulk-by-pk semantics) and
# expression-preserving (coalesce / counter increment run in the database).
_SUCCESS_UPDATE = (
    update(_GET_URLS)
    .where(
        _GET_URLS.c.id == bindparam("b_id"),
        (_GET_URLS.c.last_attempted_at.is_(None))
        | (_GET_URLS.c.last_attempted_at < bindparam("b_at")),
    )
    .values(
        last_attempted_at=bindparam("b_at"),
        last_http_status=bindparam("b_status"),
        last_success_at=bindparam("b_at"),
        last_error_kind=None,
        consecutive_failures=0,
        last_capture_id=func.coalesce(bindparam("b_capture"), _GET_URLS.c.last_capture_id),
    )
)

_FAILURE_UPDATE = (
    update(_GET_URLS)
    .where(
        _GET_URLS.c.id == bindparam("b_id"),
        (_GET_URLS.c.last_attempted_at.is_(None))
        | (_GET_URLS.c.last_attempted_at < bindparam("b_at")),
    )
    .values(
        last_attempted_at=bindparam("b_at"),
        last_http_status=bindparam("b_status"),
        last_error_kind=bindparam("b_error"),
        consecutive_failures=_GET_URLS.c.consecutive_failures + 1,
    )
)


class SweepFrontier:
    def __init__(
        self,
        *,
        batch_size: int = 100,
        flush_every: int = 50,
        flush_interval_seconds: float = 15.0,
        min_round_interval_seconds: float = 0.0,
    ) -> None:
        if isinstance(batch_size, bool) or batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if isinstance(flush_every, bool) or flush_every < 1:
            raise ValueError("flush_every must be >= 1")
        if flush_interval_seconds <= 0:
            raise ValueError("flush_interval_seconds must be > 0")
        if min_round_interval_seconds < 0:
            raise ValueError("min_round_interval_seconds must be >= 0")
        self.batch_size = batch_size
        self.flush_every = flush_every
        self.flush_interval_seconds = float(flush_interval_seconds)
        self.min_round_interval_seconds = float(min_round_interval_seconds)
        self._lock = RLock()
        self._queue: deque[SweepItem] = deque()
        self._selected: set[int] = set()
        self._outcomes: list[SweepOutcome] = []
        self._oldest_outcome_at: float | None = None
        self._round_started_monotonic = 0.0
        self._scan_id = 0
        self._watermark = 0
        self._round_tail_id = 0
        self._round_number = 1
        self._sweep_started_at: datetime | None = None
        # Fast-lane ids may jump ahead of the ordinary scan cursor. Keep their
        # current-round claims until rollover so the normal refill and repeated
        # fast-lane notifications cannot select the same URL twice.
        self._fast_lane_claims: set[int] = set()
        self._outcome_ids: set[int] = set()
        self._loaded = False

    # -- selection ----------------------------------------------------------

    def next_url(self, db: Session) -> SweepItem | None:
        """Compatibility wrapper returning only item events.

        New coordinators should use :meth:`poll_next` so they can distinguish a
        barrier, a timed round wait, and the rollover event.  The legacy
        boundary behavior remains unchanged: every non-item event is ``None``.
        """

        poll = self.poll_next(db)
        return poll.item if poll.kind == "item" else None

    def poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
    ) -> SweepPoll:
        """Return the next item or an explicit round-control event.

        ``exclude_url_ids`` is the caller's current admission-cycle boundary.
        Excluded queued items are rotated to the back, never removed.  When a
        complete pass finds no eligible queued item, ``queue_cycle`` tells the
        coordinator to wait for outstanding results and decide whether the
        whole cycle was rate-limited.  Legacy/direct callers omit the set and
        retain ordinary FIFO behavior.
        """

        with self._lock:
            self._ensure_loaded(db)
            if not self._queue:
                self._refill(db)
            if self._queue:
                excluded = exclude_url_ids or frozenset()
                for _ in range(len(self._queue)):
                    item = self._queue.popleft()
                    if item.url_id in excluded:
                        self._queue.append(item)
                        continue
                    self._selected.add(item.url_id)
                    return SweepPoll(kind="item", round_number=self._round_number, item=item)
                return SweepPoll(kind="queue_cycle", round_number=self._round_number)
            if self._selected:
                return SweepPoll(kind="barrier", round_number=self._round_number)
            wait_seconds = self._round_interval_remaining()
            if wait_seconds > 0:
                return SweepPoll(
                    kind="round_wait",
                    round_number=self._round_number,
                    wait_seconds=wait_seconds,
                )
            completed_round_number = self._round_number
            self._rollover(db)
            return SweepPoll(
                kind="rollover",
                round_number=self._round_number,
                completed_round_number=completed_round_number,
            )

    def register_fast_lane(self, db: Session, item: SweepItem) -> SweepPoll | None:
        """Register a fast-lane selection against the ordinary round barrier.

        The fast lane is allowed to jump beyond the current ``round_tail_id``.
        It is nevertheless one current-round selection: rollover waits for its
        outcome, a queued copy is removed, and repeated notifications are
        ignored until the next round.
        """

        with self._lock:
            self._ensure_loaded(db)
            url_id = int(item.url_id)
            # The persisted cursor is the current round's completion proof.
            # In particular, a verified Capture reuse settles the URL without
            # rewriting ``last_attempted_at``; that older timestamp must not
            # let a repeated fast-lane notification select the URL again.
            if (
                url_id <= self._watermark
                or url_id in self._selected
                or url_id in self._fast_lane_claims
                or url_id in self._outcome_ids
            ):
                return None
            attempted_at = (
                db.query(GetUrl.last_attempted_at)
                .filter(GetUrl.id == url_id)
                .populate_existing()
                .scalar()
            )
            if (
                attempted_at is not None
                and self._sweep_started_at is not None
                and _as_utc(attempted_at) >= self._sweep_started_at
            ):
                return None
            self._queue = deque(
                queued for queued in self._queue if queued.url_id != url_id
            )
            self._selected.add(url_id)
            self._fast_lane_claims.add(url_id)
            return SweepPoll(kind="item", round_number=self._round_number, item=item)

    def _round_interval_remaining(self) -> float:
        if not self.min_round_interval_seconds:
            return 0.0
        elapsed = time.monotonic() - self._round_started_monotonic
        return max(0.0, self.min_round_interval_seconds - elapsed)

    def record_outcome(self, db: Session, outcome: SweepOutcome) -> None:
        """Buffer a completed attempt; flush on the count or age cap."""

        if not outcome.durable:
            raise ValueError(
                "a non-durable selection must be deferred to the FIFO tail"
            )
        with self._lock:
            self._selected.discard(outcome.url_id)
            self._buffer_outcome(db, outcome)

    def defer_selected_to_back(
        self,
        db: Session,
        item: SweepItem,
        outcome: SweepOutcome,
    ) -> None:
        """Atomically release a deferred selection and append it to the FIFO.

        Enqueueing happens before a possible outcome-triggered flush.  This is
        essential for crash recovery: the queued id remains an unsettled lower
        bound while the watermark is calculated, so a non-durable deferral can
        never advance the persisted cursor past the URL.
        """

        if outcome.url_id != item.url_id:
            raise ValueError("deferred outcome url_id must match the selected item")
        if outcome.durable:
            raise ValueError("a queue deferral must use a non-durable outcome")
        with self._lock:
            was_selected = item.url_id in self._selected
            self._selected.discard(item.url_id)
            already_queued = any(
                queued.url_id == item.url_id for queued in self._queue
            )
            if not already_queued:
                self._queue.append(item)
            if was_selected:
                self._buffer_outcome(db, outcome)

    def _buffer_outcome(self, db: Session, outcome: SweepOutcome) -> None:
        """Buffer one outcome; caller must hold ``_lock``."""

        self._outcomes.append(outcome)
        self._outcome_ids.add(outcome.url_id)
        if self._oldest_outcome_at is None:
            self._oldest_outcome_at = time.monotonic()
        if (
            len(self._outcomes) >= self.flush_every
            or time.monotonic() - self._oldest_outcome_at >= self.flush_interval_seconds
        ):
            self.flush(db)

    def flush(self, db: Session) -> int:
        """Write buffered outcomes and advance the watermark in one commit.

        The commit is fact recording, not coordination: on PostgreSQL it can
        skip the WAL-fsync wait (``SET LOCAL synchronous_commit = off``). A
        crash loses at most the last flush window, and because the watermark
        moves in this same transaction the loss stays consistent — restart
        simply re-attempts those URLs.
        """

        with self._lock:
            if not self._outcomes:
                return 0
            try:
                verify_capture_settlement_receipts(
                    db,
                    _distinct_capture_receipts(self._outcomes),
                )
                if db.get_bind().dialect.name == "postgresql":
                    db.execute(text("SET LOCAL synchronous_commit = off"))
                successes = []
                failures = []
                for outcome in self._outcomes:
                    if not outcome.durable or not outcome.write_url_state:
                        continue
                    if outcome.error_kind is None:
                        successes.append(
                            {
                                "b_id": outcome.url_id,
                                "b_at": outcome.attempted_at,
                                "b_status": outcome.http_status,
                                "b_capture": outcome.capture_id,
                            }
                        )
                    else:
                        failures.append(
                            {
                                "b_id": outcome.url_id,
                                "b_at": outcome.attempted_at,
                                "b_status": outcome.http_status,
                                "b_error": outcome.error_kind,
                            }
                        )
                if successes:
                    db.execute(_SUCCESS_UPDATE, successes)
                if failures:
                    db.execute(_FAILURE_UPDATE, failures)
                db.expire_all()
                pending_ids = [item.url_id for item in self._queue]
                pending_ids.extend(self._selected)
                watermark = (
                    min(self._scan_id, min(pending_ids) - 1)
                    if pending_ids
                    else self._scan_id
                )
                self._persist_state(db, cursor=watermark)
                db.commit()
            except BaseException as error:
                try:
                    db.rollback()
                except BaseException as rollback_error:
                    raise BaseExceptionGroup(
                        "sweep outcome flush and rollback both failed",
                        [error, rollback_error],
                    ) from None
                raise
            flushed = len(self._outcomes)
            self._outcomes.clear()
            self._outcome_ids.clear()
            self._oldest_outcome_at = None
            self._watermark = watermark
            return flushed

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "sweep-frontier-status-v1",
                "source": "process_local_memory",
                "round_number": self._round_number,
                "sweep_started_at": (
                    self._sweep_started_at.isoformat() if self._sweep_started_at else None
                ),
                "scan_id": self._scan_id,
                "watermark": self._watermark,
                "round_tail_id": self._round_tail_id,
                "queue_size": len(self._queue),
                "selected_count": len(self._selected),
                "unflushed_outcomes": len(self._outcomes),
                "batch_size": self.batch_size,
                "flush_every": self.flush_every,
                "flush_interval_seconds": self.flush_interval_seconds,
                "min_round_interval_seconds": self.min_round_interval_seconds,
            }

    def clear(self) -> None:
        """Forget process-local queue state (tests / restart simulation)."""

        with self._lock:
            self._queue.clear()
            self._selected.clear()
            self._outcomes.clear()
            self._oldest_outcome_at = None
            self._scan_id = 0
            self._watermark = 0
            self._round_tail_id = 0
            self._round_number = 1
            self._sweep_started_at = None
            self._fast_lane_claims.clear()
            self._outcome_ids.clear()
            self._loaded = False

    # -- internals ----------------------------------------------------------

    def _ensure_loaded(self, db: Session) -> None:
        if self._loaded:
            return
        state = db.get(SweepState, 1)
        if state is None:
            state = SweepState(id=1, cursor=0, sweep_started_at=datetime.now(UTC), round_number=1)
            db.add(state)
            db.commit()
        self._watermark = state.cursor
        self._scan_id = state.cursor
        self._round_number = state.round_number
        self._sweep_started_at = _as_utc(state.sweep_started_at) or datetime.now(UTC)
        self._round_started_monotonic = time.monotonic()
        self._round_tail_id = self._snapshot_round_tail(db)
        self._loaded = True

    def _refill(self, db: Session) -> None:
        rows = (
            db.query(GetUrl.id, GetUrl.original_url, ApexDomain.id, GetUrl.topic_score)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                GetUrl.id > self._scan_id,
                GetUrl.id <= self._round_tail_id,
                GetUrl.is_deleted.is_(False),
                GetUrl.suppression_reason.is_(None),
                ApexDomain.status.not_in(("paused", "banned")),
                (GetUrl.last_attempted_at.is_(None)) | (GetUrl.last_attempted_at < self._sweep_started_at),
            )
            .filter(
                GetUrl.id.not_in(self._fast_lane_claims)
                if self._fast_lane_claims
                else True
            )
            .order_by(GetUrl.id.asc())
            .limit(self.batch_size)
            .all()
        )
        if rows:
            self._scan_id = rows[-1][0]
            self._queue.extend(
                SweepItem(
                    url_id=row[0],
                    url=row[1],
                    apex_id=row[2],
                    topic_score=row[3],
                    apex_key=extract_apex_domain(row[1]) or "",
                )
                for row in rows
            )
        else:
            # Scan frontier hit this round's fixed tail; park it there so the
            # watermark can advance past skipped (already-attempted) rows.
            self._scan_id = max(self._scan_id, self._round_tail_id)

    def _rollover(self, db: Session) -> None:
        """Round barrier passed (queue empty, nothing outstanding): flush and
        restart the scan from id 0 with a fresh round timestamp."""

        self.flush(db)
        try:
            self._round_number += 1
            self._sweep_started_at = datetime.now(UTC)
            self._round_started_monotonic = time.monotonic()
            self._scan_id = 0
            self._watermark = 0
            self._round_tail_id = self._snapshot_round_tail(db)
            self._fast_lane_claims.clear()
            self._persist_state(db, cursor=0)
            db.commit()
        except BaseException as error:
            recovery_errors: list[BaseException] = []
            try:
                db.rollback()
            except BaseException as rollback_error:
                recovery_errors.append(rollback_error)
            self.clear()
            if not recovery_errors:
                try:
                    db.expire_all()
                    self._ensure_loaded(db)
                except BaseException as reload_error:
                    recovery_errors.append(reload_error)
            if recovery_errors:
                raise BaseExceptionGroup(
                    "sweep rollover and state recovery both failed",
                    [error, *recovery_errors],
                ) from None
            raise

    @staticmethod
    def _snapshot_round_tail(db: Session) -> int:
        tail = db.query(GetUrl.id).order_by(GetUrl.id.desc()).limit(1).scalar()
        return 0 if tail is None else int(tail)

    def _persist_state(self, db: Session, *, cursor: int) -> None:
        state = db.get(SweepState, 1)
        if state is None:
            state = SweepState(id=1)
            db.add(state)
        state.cursor = cursor
        state.sweep_started_at = self._sweep_started_at
        state.round_number = self._round_number


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _distinct_capture_receipts(
    outcomes: list[SweepOutcome],
) -> tuple[CaptureSettlementReceipt, ...]:
    receipts: dict[tuple[str, int], CaptureSettlementReceipt] = {}
    for outcome in outcomes:
        receipt = outcome.capture_receipt
        if receipt is None:
            continue
        key = receipt.capture.key
        previous = receipts.setdefault(key, receipt)
        if previous != receipt:
            raise ValueError("conflicting Capture receipts in one sweep flush")
    return tuple(receipts.values())


__all__ = ["SweepFrontier", "SweepItem", "SweepOutcome", "SweepPoll"]
