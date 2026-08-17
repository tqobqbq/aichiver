"""Process-local FIFO sweep over ``get_urls`` in durable id order.

Only two facts survive a process restart: the completed scan ``cursor`` and
the current sweep's ``sweep_started_at``.  The read position, fixed tail,
queue, in-flight selections, and completion prefix are coordinator-local.

The in-memory read position may run ahead of work.  The completed cursor may
not: it is bounded by the smallest queued or in-flight URL and is persisted
only in coarse batches.  A crash can therefore repeat work, but cannot make a
durable cursor jump over a selected URL that has not settled.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import AbstractSet, Callable, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from webarchiver.db.enums import ApexDomainStatus
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SweepState,
)
from webarchiver.time import (
    decode_project_second,
    encode_project_second,
    unix_seconds,
)
from webarchiver.url_identity import reconstruct_persisted_url


@dataclass(frozen=True, slots=True)
class SweepItem:
    """One selected URL detached from its selection session."""

    url_id: int
    url: str
    apex_id: int
    apex_hostname: str
    topic_score: int | None = None
    feedback_attempt_id: int | None = None
    last_attempted_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SweepPoll:
    """One explicit coordinator observation of the sweep."""

    kind: Literal["item", "barrier", "queue_cycle", "round_wait", "rollover"]
    item: SweepItem | None = None
    wait_seconds: float | None = None


class SweepFrontier:
    """Single-coordinator sweep with a lazily persisted safe cursor."""

    def __init__(
        self,
        *,
        batch_size: int = 100,
        flush_every: int = 1_024,
        flush_interval_seconds: float = 30.0,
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
        self.batch_size = int(batch_size)
        self.flush_every = int(flush_every)
        self.flush_interval_seconds = float(flush_interval_seconds)
        self.min_round_interval_seconds = float(min_round_interval_seconds)

        self._lock = RLock()
        self._queue: deque[SweepItem] = deque()
        self._selected: set[int] = set()
        self._scan_id = 0
        self._volatile_cursor = 0
        self._persisted_cursor = 0
        self._round_tail_id = 0
        self._sweep_started_at: datetime | None = None
        self._round_started_monotonic = 0.0
        self._last_flush_monotonic = 0.0
        self._settled_since_flush = 0

        # A fast-lane URL can sit beyond the ordinary read position.  Retain
        # its claim until the scan passes it (or rollover) to prevent a second
        # selection from the ordinary FIFO.
        self._fast_lane_claims: set[int] = set()
        self._loaded = False

    # -- selection ------------------------------------------------------

    def poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> SweepPoll:
        """Return the next item or a coordinator control event.

        Excluded queued items rotate to the FIFO tail.  ``queue_cycle`` means
        the caller made one complete admission pass without finding another
        eligible item; the queue itself remains intact.
        """

        with self._lock:
            self._ensure_loaded(db, before_commit=before_commit)
            self._flush_if_due(db, before_commit=before_commit)
            while True:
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
                        return SweepPoll(kind="item", item=item)
                    return SweepPoll(kind="queue_cycle")

                if self._selected:
                    return SweepPoll(kind="barrier")

                # The fixed tail is scanned and every selected item settled.
                # Persist the safe boundary before attempting an atomic round
                # transition.
                self.flush(db, before_commit=before_commit)
                # Selection/refill reads must not remain open across a wait,
                # and the rollover clock must be read in a fresh transaction.
                db.rollback()
                interval_wait = self._round_interval_remaining()
                if interval_wait > 0:
                    return SweepPoll(kind="round_wait", wait_seconds=interval_wait)
                return self._rollover(db, before_commit=before_commit)

    def register_fast_lane(
        self,
        db: Session,
        item: SweepItem,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> SweepPoll | None:
        """Select one unscanned fast-feedback URL ahead of the FIFO."""

        with self._lock:
            self._ensure_loaded(db, before_commit=before_commit)
            url_id = int(item.url_id)
            queued = any(queued.url_id == url_id for queued in self._queue)
            if (
                (url_id <= self._scan_id and not queued)
                or url_id in self._selected
                or url_id in self._fast_lane_claims
            ):
                return None
            attempted_at = (
                db.query(GetUrlState.last_attempted_at)
                .filter(GetUrlState.url_id == url_id)
                .populate_existing()
                .scalar()
            )
            if (
                attempted_at is not None
                and self._sweep_started_at is not None
                and _as_utc(attempted_at) >= self._sweep_started_at
            ):
                return None
            if queued:
                self._queue = deque(
                    queued_item
                    for queued_item in self._queue
                    if queued_item.url_id != url_id
                )
            self._selected.add(url_id)
            self._fast_lane_claims.add(url_id)
            return SweepPoll(kind="item", item=item)

    def record_completion(
        self,
        db: Session,
        url_id: int,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> None:
        """Settle an outcome that is already durably known.

        No per-URL completion row is written.  The coordinator removes the URL
        from the pending set, advances only the now-safe prefix, and writes the
        singleton cursor lazily.
        """

        with self._lock:
            identifier = int(url_id)
            if identifier not in self._selected:
                raise RuntimeError("sweep completion does not own a selected URL")
            self._selected.remove(identifier)
            self._settled_since_flush += 1
            self._advance_volatile_cursor()
            self._flush_if_due(db, before_commit=before_commit)

    def defer_selected_to_back(self, item: SweepItem) -> bool:
        """Release one uncommitted selection to the FIFO without DB effects."""

        with self._lock:
            if item.url_id not in self._selected:
                return False
            self._selected.remove(item.url_id)
            if not any(queued.url_id == item.url_id for queued in self._queue):
                self._queue.append(item)
            return True

    # -- persistence ----------------------------------------------------

    def flush(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None = None,
    ) -> int:
        """Persist the current safe cursor in one short transaction."""

        with self._lock:
            self._advance_volatile_cursor()
            if self._volatile_cursor <= self._persisted_cursor:
                return 0
            state = (
                db.query(SweepState)
                .filter(SweepState.id == 1)
                .populate_existing()
                .one_or_none()
            )
            if (
                state is None
                or _as_utc(state.sweep_started_at) != self._sweep_started_at
            ):
                db.rollback()
                self.clear()
                raise RuntimeError("durable sweep generation changed unexpectedly")

            completed = self._settled_since_flush
            target = self._volatile_cursor
            state.cursor = target
            try:
                if before_commit is not None:
                    before_commit()
                db.commit()
            except BaseException as error:
                try:
                    db.rollback()
                except BaseException as rollback_error:
                    raise BaseExceptionGroup(
                        "sweep cursor flush and rollback both failed",
                        [error, rollback_error],
                    ) from None
                raise
            self._persisted_cursor = target
            self._settled_since_flush = 0
            self._last_flush_monotonic = time.monotonic()
            return completed

    def _flush_if_due(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        if self._volatile_cursor <= self._persisted_cursor:
            return
        if (
            self._settled_since_flush >= self.flush_every
            or time.monotonic() - self._last_flush_monotonic
            >= self.flush_interval_seconds
        ):
            self.flush(db, before_commit=before_commit)

    def _advance_volatile_cursor(self) -> None:
        pending = [item.url_id for item in self._queue]
        pending.extend(self._selected)
        candidate = min(self._scan_id, min(pending) - 1) if pending else self._scan_id
        self._volatile_cursor = max(self._volatile_cursor, max(0, candidate))

    # -- observation / reset -------------------------------------------

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "sweep-frontier-status-v2",
                "source": "process_local_memory",
                "sweep_started_at": unix_seconds(self._sweep_started_at),
                "scan_id": self._scan_id,
                "volatile_cursor": self._volatile_cursor,
                "persisted_cursor": self._persisted_cursor,
                "round_tail_id": self._round_tail_id,
                "queue_size": len(self._queue),
                "in_flight_count": len(self._selected),
                "pending_count": len(self._queue) + len(self._selected),
                "settled_since_flush": self._settled_since_flush,
                "batch_size": self.batch_size,
                "flush_every": self.flush_every,
                "flush_interval_seconds": self.flush_interval_seconds,
                "min_round_interval_seconds": self.min_round_interval_seconds,
            }

    def clear(self) -> None:
        """Forget all process-local state (restart simulation / recovery)."""

        with self._lock:
            self._queue.clear()
            self._selected.clear()
            self._scan_id = 0
            self._volatile_cursor = 0
            self._persisted_cursor = 0
            self._round_tail_id = 0
            self._sweep_started_at = None
            self._round_started_monotonic = 0.0
            self._last_flush_monotonic = 0.0
            self._settled_since_flush = 0
            self._fast_lane_claims.clear()
            self._loaded = False

    # -- internals ------------------------------------------------------

    def _ensure_loaded(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> None:
        if self._loaded:
            return
        state = (
            db.query(SweepState)
            .filter(SweepState.id == 1)
            .populate_existing()
            .one_or_none()
        )
        try:
            durable_cursor = (
                0 if state is None else _validate_durable_cursor(state.cursor)
            )
        except RuntimeError as cursor_error:
            try:
                db.rollback()
            except BaseException as rollback_error:
                self.clear()
                raise BaseExceptionGroup(
                    "invalid durable sweep cursor and rollback both failed",
                    [cursor_error, rollback_error],
                ) from None
            self.clear()
            raise

        if state is None or state.sweep_started_at is None:
            started_at, _ = _database_project_second(db)
            if state is None:
                state = SweepState(id=1)
                db.add(state)
            state.cursor = 0
            durable_cursor = 0
            state.sweep_started_at = started_at
            try:
                if before_commit is not None:
                    before_commit()
                db.commit()
            except BaseException as error:
                try:
                    db.rollback()
                except BaseException as rollback_error:
                    raise BaseExceptionGroup(
                        "sweep initialization and rollback both failed",
                        [error, rollback_error],
                    ) from None
                raise

        self._persisted_cursor = durable_cursor
        self._volatile_cursor = durable_cursor
        self._scan_id = durable_cursor
        self._sweep_started_at = _as_utc(state.sweep_started_at)
        now_mono = time.monotonic()
        self._round_started_monotonic = now_mono
        self._last_flush_monotonic = now_mono
        self._round_tail_id = self._snapshot_round_tail(db)
        self._loaded = True

    def _refill(self, db: Session) -> None:
        rows = (
            db.query(
                GetUrl.id,
                GetUrl.is_https,
                GetUrl.path,
                FullDomain.subdomain,
                ApexDomain.id,
                ApexDomain.apex_hostname,
                GetUrlState.topic_score,
                GetUrlState.last_attempted_at,
            )
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                GetUrl.id > self._scan_id,
                GetUrl.id <= self._round_tail_id,
                GetUrlState.suppression_reason.is_(None),
                ApexDomain.status.not_in(
                    (ApexDomainStatus.PAUSED, ApexDomainStatus.BANNED)
                ),
                (GetUrlState.last_attempted_at.is_(None))
                | (GetUrlState.last_attempted_at < self._sweep_started_at),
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
            self._scan_id = int(rows[-1][0])
            self._queue.extend(
                SweepItem(
                    url_id=int(row[0]),
                    url=reconstruct_persisted_url(
                        apex_hostname=str(row[5]),
                        subdomain=row[3],
                        is_https=bool(row[1]),
                        path=str(row[2]),
                    ),
                    apex_id=int(row[4]),
                    apex_hostname=str(row[5]),
                    topic_score=row[6],
                    last_attempted_at=_as_utc(row[7]),
                )
                for row in rows
            )
        else:
            self._scan_id = max(self._scan_id, self._round_tail_id)

        if self._fast_lane_claims:
            self._fast_lane_claims = {
                url_id for url_id in self._fast_lane_claims if url_id > self._scan_id
            }
        self._advance_volatile_cursor()

    def _round_interval_remaining(self) -> float:
        if not self.min_round_interval_seconds:
            return 0.0
        elapsed = time.monotonic() - self._round_started_monotonic
        return max(0.0, self.min_round_interval_seconds - elapsed)

    def _rollover(
        self,
        db: Session,
        *,
        before_commit: Callable[[], None] | None,
    ) -> SweepPoll:
        """Atomically start a new sweep, or ask the coordinator to wait."""

        previous = self._sweep_started_at
        if previous is None:
            self.clear()
            raise RuntimeError("loaded sweep has no start time")
        candidate, raw_now = _database_project_second(db)
        if candidate <= previous:
            db.rollback()
            until_next = (previous + timedelta(seconds=1) - raw_now).total_seconds()
            # Poll the database clock in fresh, short transactions.  The cap
            # also keeps shutdown and recovery responsive after clock rollback.
            return SweepPoll(
                kind="round_wait",
                wait_seconds=min(1.0, max(0.001, until_next)),
            )

        state = (
            db.query(SweepState)
            .filter(SweepState.id == 1)
            .populate_existing()
            .one_or_none()
        )
        if state is None or _as_utc(state.sweep_started_at) != previous:
            db.rollback()
            self.clear()
            raise RuntimeError("durable sweep generation changed unexpectedly")
        state.cursor = 0
        state.sweep_started_at = candidate
        next_tail_id = self._snapshot_round_tail(db)
        try:
            if before_commit is not None:
                before_commit()
            db.commit()
        except BaseException as error:
            try:
                db.rollback()
            except BaseException as rollback_error:
                self.clear()
                raise BaseExceptionGroup(
                    "sweep rollover and rollback both failed",
                    [error, rollback_error],
                ) from None
            self.clear()
            raise

        self._fast_lane_claims.clear()
        self._scan_id = 0
        self._volatile_cursor = 0
        self._persisted_cursor = 0
        self._sweep_started_at = candidate
        self._settled_since_flush = 0
        now_mono = time.monotonic()
        self._round_started_monotonic = now_mono
        self._last_flush_monotonic = now_mono
        self._round_tail_id = next_tail_id
        return SweepPoll(kind="rollover")

    @staticmethod
    def _snapshot_round_tail(db: Session) -> int:
        tail = db.query(GetUrl.id).order_by(GetUrl.id.desc()).limit(1).scalar()
        return 0 if tail is None else int(tail)


def _database_project_second(db: Session) -> tuple[datetime, datetime]:
    """Read the advancing database clock and floor it through the codec."""

    raw = db.execute(select(func.clock_timestamp())).scalar_one()
    raw_utc = _as_utc(raw)
    if raw_utc is None:  # pragma: no cover - PostgreSQL never returns NULL.
        raise RuntimeError("database clock returned NULL")
    return decode_project_second(encode_project_second(raw_utc)), raw_utc


def _validate_durable_cursor(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError("durable sweep cursor is invalid")
    return value


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = ["SweepFrontier", "SweepItem", "SweepPoll"]
