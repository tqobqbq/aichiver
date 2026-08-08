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
  and may run ahead. The persisted ``cursor`` is the completion watermark. It
  advances only from durable per-round completion markers, and marker deletion
  is committed in the same transaction as the new cursor.
- Round barrier. A new round starts only after the queue is drained, no
  selection is outstanding, and completion notices are flushed — otherwise leftover
  in-flight items would be misread against the new ``sweep_started_at``.

The process-local queue is a real FIFO ``deque`` of plain ``SweepItem`` values
(never ORM instances), so items may cross thread boundaries. A rate-limit deferral moves the
selected item to the back of this same queue without stamping ``get_urls``.
Single crawl process per database: mutual exclusion lives in this object's
lock, not in row leases.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import AbstractSet, Callable, Literal

from sqlalchemy.orm import Session

from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    SweepCompletion,
    SweepState,
)
from webarchiver.time import unix_seconds


@dataclass(frozen=True, slots=True)
class SweepItem:
    """One selected URL, detached from any session.

    Apex identity comes from the joined durable row, never by reparsing the URL.
    """

    url_id: int
    url: str
    apex_id: int
    apex_hostname: str
    topic_score: int | None = None
    feedback_attempt_id: int | None = None
    last_attempted_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SweepPoll:
    """One explicit coordinator observation of the sweep state.

    Explicit kinds keep coordinators from mistaking an outstanding-item
    barrier for a completed round and let them combine the sweep's minimum
    delay with limiter and active-plan wakeups without inspecting ORM state.
    """

    kind: Literal["item", "barrier", "queue_cycle", "round_wait", "rollover"]
    round_number: int
    item: SweepItem | None = None
    completed_round_number: int | None = None
    wait_seconds: float | None = None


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
        self._completions: list[int] = []
        self._oldest_completion_at: float | None = None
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
        self._completion_ids: set[int] = set()
        self._loaded = False

    # -- selection ----------------------------------------------------------

    def poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> SweepPoll:
        """Return the next item or an explicit round-control event.

        ``exclude_url_ids`` is the caller's current admission-cycle boundary.
        Excluded queued items are rotated to the back, never removed.  When a
        complete pass finds no eligible queued item, ``queue_cycle`` tells the
        coordinator to wait for outstanding results and decide whether the
        whole cycle was rate-limited.
        """

        with self._lock:
            self._ensure_loaded(db, before_commit=before_commit)
            while True:
                if not self._queue:
                    self._refill(db)
                    self._recover_visible_completions(
                        db,
                        before_commit=before_commit,
                    )
                if self._queue:
                    excluded = exclude_url_ids or frozenset()
                    consumed_completion = False
                    for _ in range(len(self._queue)):
                        item = self._queue.popleft()
                        if item.url_id in excluded:
                            self._queue.append(item)
                            continue
                        if self._has_committed_completion(db, item.url_id):
                            consumed_completion = True
                            self._buffer_completion(
                                db,
                                item.url_id,
                                before_commit=before_commit,
                            )
                            continue
                        self._selected.add(item.url_id)
                        return SweepPoll(
                            kind="item",
                            round_number=self._round_number,
                            item=item,
                        )
                    if self._queue:
                        return SweepPoll(
                            kind="queue_cycle",
                            round_number=self._round_number,
                        )
                    if consumed_completion:
                        continue
                if self._selected:
                    return SweepPoll(kind="barrier", round_number=self._round_number)
                if self._completions:
                    self.flush(db, before_commit=before_commit)
                wait_seconds = self._round_interval_remaining()
                if wait_seconds > 0:
                    return SweepPoll(
                        kind="round_wait",
                        round_number=self._round_number,
                        wait_seconds=wait_seconds,
                    )
                completed_round_number = self._round_number
                self._rollover(db, before_commit=before_commit)
                return SweepPoll(
                    kind="rollover",
                    round_number=self._round_number,
                    completed_round_number=completed_round_number,
                )

    def register_fast_lane(
        self,
        db: Session,
        item: SweepItem,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> SweepPoll | None:
        """Register a fast-lane selection against the ordinary round barrier.

        The fast lane is allowed to jump beyond the current ``round_tail_id``.
        It is nevertheless one current-round selection: rollover waits for its
        completion, a queued copy is removed, and repeated notifications are
        ignored until the next round.
        """

        with self._lock:
            self._ensure_loaded(db, before_commit=before_commit)
            url_id = int(item.url_id)
            # The persisted cursor is the current round's completion proof.
            # In particular, a verified Capture reuse settles the URL without
            # rewriting ``last_attempted_at``; that older timestamp must not
            # let a repeated fast-lane notification select the URL again.
            if (
                url_id <= self._watermark
                or url_id in self._selected
                or url_id in self._fast_lane_claims
                or url_id in self._completion_ids
                or self._has_committed_completion(db, url_id)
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

    def record_completion(
        self,
        db: Session,
        url_id: int,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> None:
        """Buffer notice of a marker already committed for a selected URL."""

        with self._lock:
            identifier = int(url_id)
            if identifier not in self._selected:
                if identifier in self._completion_ids:
                    return
                raise RuntimeError("sweep completion does not own a selected URL")
            self._selected.remove(identifier)
            self._buffer_completion(
                db,
                identifier,
                before_commit=before_commit,
            )

    def defer_selected_to_back(self, item: SweepItem) -> bool:
        """Release one uncommitted selection to the FIFO without DB effects."""

        with self._lock:
            if item.url_id not in self._selected:
                return False
            self._selected.remove(item.url_id)
            if not any(queued.url_id == item.url_id for queued in self._queue):
                self._queue.append(item)
            return True

    def _buffer_completion(
        self,
        db: Session,
        url_id: int,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        """Buffer one committed marker notice; caller holds ``_lock``."""

        self._buffer_completions(
            db,
            (url_id,),
            before_commit=before_commit,
        )

    def _buffer_completions(
        self,
        db: Session,
        url_ids: tuple[int, ...],
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        added = False
        for url_id in url_ids:
            if url_id in self._completion_ids:
                continue
            self._completions.append(url_id)
            self._completion_ids.add(url_id)
            added = True
        if not added:
            return
        if self._oldest_completion_at is None:
            self._oldest_completion_at = time.monotonic()
        if (
            len(self._completions) >= self.flush_every
            or time.monotonic() - self._oldest_completion_at
            >= self.flush_interval_seconds
        ):
            self.flush(db, before_commit=before_commit)

    def flush(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> int:
        """Advance the continuous watermark and consume its durable markers."""

        with self._lock:
            if not self._completions:
                return 0
            flushed = len(self._completions)
            try:
                state = (
                    db.query(SweepState)
                    .filter(SweepState.id == 1)
                    .populate_existing()
                    .one()
                )
                if (
                    int(state.round_number) == self._round_number
                    and int(state.cursor) > self._watermark
                ):
                    self._watermark = int(state.cursor)
                    self._completions = [
                        url_id
                        for url_id in self._completions
                        if url_id > self._watermark
                    ]
                    self._completion_ids = set(self._completions)
                    if not self._completions:
                        self._oldest_completion_at = None
                        db.rollback()
                        return flushed

                committed = {
                    int(url_id)
                    for (url_id,) in db.query(SweepCompletion.url_id)
                    .filter(
                        SweepCompletion.round_number == self._round_number,
                        SweepCompletion.url_id.in_(self._completion_ids),
                    )
                    .all()
                }
                missing = self._completion_ids - committed
                if missing:
                    raise RuntimeError(
                        "sweep completion marker is not durably visible: "
                        + ",".join(str(value) for value in sorted(missing))
                    )
                pending_ids = [item.url_id for item in self._queue]
                pending_ids.extend(self._selected)
                watermark = (
                    min(self._scan_id, min(pending_ids) - 1)
                    if pending_ids
                    else self._scan_id
                )
                db.query(SweepCompletion).filter(
                    SweepCompletion.round_number == self._round_number,
                    SweepCompletion.url_id <= watermark,
                ).delete(synchronize_session=False)
                self._persist_state(db, cursor=watermark)
                if before_commit is not None:
                    before_commit()
                db.commit()
            except BaseException as error:
                try:
                    db.rollback()
                except BaseException as rollback_error:
                    raise BaseExceptionGroup(
                        "sweep completion flush and rollback both failed",
                        [error, rollback_error],
                    ) from None
                raise
            self._completions.clear()
            self._completion_ids.clear()
            self._oldest_completion_at = None
            self._watermark = watermark
            return flushed

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "sweep-frontier-status-v1",
                "source": "process_local_memory",
                "round_number": self._round_number,
                "sweep_started_at": unix_seconds(self._sweep_started_at),
                "scan_id": self._scan_id,
                "watermark": self._watermark,
                "round_tail_id": self._round_tail_id,
                "queue_size": len(self._queue),
                "selected_count": len(self._selected),
                "unflushed_completions": len(self._completions),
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
            self._completions.clear()
            self._oldest_completion_at = None
            self._scan_id = 0
            self._watermark = 0
            self._round_tail_id = 0
            self._round_number = 1
            self._sweep_started_at = None
            self._fast_lane_claims.clear()
            self._completion_ids.clear()
            self._loaded = False

    # -- internals ----------------------------------------------------------

    def _has_committed_completion(self, db: Session, url_id: int) -> bool:
        return (
            db.query(SweepCompletion.url_id)
            .filter(
                SweepCompletion.round_number == self._round_number,
                SweepCompletion.url_id == url_id,
            )
            .scalar()
            is not None
        )

    def _recover_visible_completions(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        """Recover markers whose ids are now behind the durable scan frontier."""

        if self._scan_id <= self._watermark:
            return
        marker_ids = tuple(
            int(url_id)
            for (url_id,) in db.query(SweepCompletion.url_id)
            .filter(
                SweepCompletion.round_number == self._round_number,
                SweepCompletion.url_id > self._watermark,
                SweepCompletion.url_id <= self._scan_id,
            )
            .order_by(SweepCompletion.url_id.asc())
            .all()
        )
        if marker_ids:
            self._buffer_completions(
                db,
                marker_ids,
                before_commit=before_commit,
            )

    def _ensure_loaded(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        if self._loaded:
            return
        state = db.get(SweepState, 1)
        if state is None:
            state = SweepState(id=1, cursor=0, sweep_started_at=datetime.now(UTC), round_number=1)
            db.add(state)
            if before_commit is not None:
                before_commit()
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
            db.query(
                GetUrl.id,
                GetUrl.original_url,
                ApexDomain.id,
                ApexDomain.apex_hostname,
                GetUrl.topic_score,
                GetUrl.last_attempted_at,
            )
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
                    apex_hostname=str(row[3]),
                    topic_score=row[4],
                    last_attempted_at=_as_utc(row[5]),
                )
                for row in rows
            )
        else:
            # Scan frontier hit this round's fixed tail; park it there so the
            # watermark can advance past skipped (already-attempted) rows.
            self._scan_id = max(self._scan_id, self._round_tail_id)

    def _rollover(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        """Round barrier passed (queue empty, nothing outstanding): flush and
        restart the scan from id 0 with a fresh round timestamp."""

        self.flush(db, before_commit=before_commit)
        try:
            completed_round = self._round_number
            db.query(SweepCompletion).filter(
                SweepCompletion.round_number == completed_round
            ).delete(synchronize_session=False)
            self._round_number += 1
            self._sweep_started_at = datetime.now(UTC)
            self._round_started_monotonic = time.monotonic()
            self._scan_id = 0
            self._watermark = 0
            self._round_tail_id = self._snapshot_round_tail(db)
            self._fast_lane_claims.clear()
            self._persist_state(db, cursor=0)
            if before_commit is not None:
                before_commit()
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
                    self._ensure_loaded(db, before_commit=before_commit)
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

__all__ = ["SweepFrontier", "SweepItem", "SweepPoll"]
