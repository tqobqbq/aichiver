"""Sweep frontier: round-robin cursor scan over ``get_urls``.

Scheduling model (docs/2026-07-10-get-post-split-and-sweep-frontier-design.md §4):

- Discovery order. Batches are read at ``id > scan_id`` in id order; there is
  no priority ordering. ``topic_score`` gates admission at discovery time, not
  selection here.
- Rounds. A row is due when ``last_attempted_at`` is NULL or predates
  ``sweep_started_at``. Failure also stamps ``last_attempted_at`` — a failed
  URL is done for this round and naturally retried next round.
- Two positions, two meanings. The in-memory ``scan_id`` is the read frontier
  and may run ahead. The persisted ``cursor`` is the completion watermark: it
  only advances, inside the same transaction as the outcome flush, once every
  selected id at or below it has its outcome recorded. Restart rescans from
  the watermark; re-attempts are bounded by one flush window.
- Round barrier. A new round starts only after the queue is drained, no
  selection is outstanding, and outcomes are flushed — otherwise leftover
  in-flight items would be misread against the new ``sweep_started_at``.

The queue holds plain ``SweepItem`` values (never ORM instances), so items may
cross thread boundaries; each worker records its outcome with its own session.
Single crawl process per database: mutual exclusion lives in this object's
lock, not in row leases.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import bindparam, func, text, update
from sqlalchemy.orm import Session
from threading import RLock

from webarchiver.db.models import ApexDomain, FullDomain, GetUrl, SweepState
from webarchiver.scheduler.domain_identity import extract_apex_domain


@dataclass(frozen=True, slots=True)
class SweepItem:
    """One selected URL, detached from any session.

    ``apex_key`` is the apex hostname — the politeness key shared with the
    fetch choke point (capture/politeness.py), precomputed at selection so
    dispatch peeks never re-parse the URL.
    """

    url_id: int
    url: str
    apex_id: int
    topic_score: int | None = None
    apex_key: str = ""


@dataclass(frozen=True, slots=True)
class SweepOutcome:
    """One completed attempt, buffered until the next flush.

    ``durable=False`` releases the selection (the round barrier and watermark
    move on) without stamping the row — used when the attempt was pre-empted
    by something that is not a URL outcome, e.g. trial quota.
    """

    url_id: int
    attempted_at: datetime
    error_kind: str | None = None
    http_status: int | None = None
    capture_id: int | None = None
    content_signature: str | None = None
    durable: bool = True


_GET_URLS = GetUrl.__table__

# Core-table statements: executemany-safe (no ORM bulk-by-pk semantics) and
# expression-preserving (coalesce / counter increment run in the database).
_SUCCESS_UPDATE = (
    update(_GET_URLS)
    .where(_GET_URLS.c.id == bindparam("b_id"))
    .values(
        last_attempted_at=bindparam("b_at"),
        last_http_status=bindparam("b_status"),
        last_success_at=bindparam("b_at"),
        last_error_kind=None,
        consecutive_failures=0,
        last_capture_id=func.coalesce(bindparam("b_capture"), _GET_URLS.c.last_capture_id),
        content_signature=func.coalesce(bindparam("b_signature"), _GET_URLS.c.content_signature),
    )
)

_FAILURE_UPDATE = (
    update(_GET_URLS)
    .where(_GET_URLS.c.id == bindparam("b_id"))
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
        self._queue: list[SweepItem] = []
        self._selected: set[int] = set()
        self._outcomes: list[SweepOutcome] = []
        self._oldest_outcome_at: float | None = None
        self._round_started_monotonic = 0.0
        self._scan_id = 0
        self._watermark = 0
        self._round_number = 1
        self._sweep_started_at: datetime | None = None
        self._loaded = False

    # -- selection ----------------------------------------------------------

    def next_url(self, db: Session) -> SweepItem | None:
        """Pop the next due URL, refilling from the scan frontier as needed.

        Returns None at the round boundary: either a selection is still
        outstanding (barrier holds, no rollover) or the round is exhausted —
        in which case it has been rolled over and the NEXT call starts the
        new round. Callers treat None as "idle", not "empty forever".
        """

        with self._lock:
            self._ensure_loaded(db)
            if not self._queue:
                self._refill(db)
            if not self._queue:
                if not self._selected and self._round_interval_elapsed():
                    self._rollover(db)
                return None
            item = self._queue.pop(0)
            self._selected.add(item.url_id)
            return item

    def _round_interval_elapsed(self) -> bool:
        """A round faster than the minimum interval idles at the boundary
        instead of rolling over — keeps tiny tables from re-crawling in a
        tight loop (§4 knob; per-apex politeness still bounds request rate)."""

        if not self.min_round_interval_seconds:
            return True
        return time.monotonic() - self._round_started_monotonic >= self.min_round_interval_seconds

    def record_outcome(self, db: Session, outcome: SweepOutcome) -> None:
        """Buffer a completed attempt; flush on the count or age cap."""

        with self._lock:
            self._selected.discard(outcome.url_id)
            self._outcomes.append(outcome)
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
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET LOCAL synchronous_commit = off"))
            successes = []
            failures = []
            for outcome in self._outcomes:
                if not outcome.durable:
                    continue
                if outcome.error_kind is None:
                    successes.append(
                        {
                            "b_id": outcome.url_id,
                            "b_at": outcome.attempted_at,
                            "b_status": outcome.http_status,
                            "b_capture": outcome.capture_id,
                            "b_signature": outcome.content_signature,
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
            db.expire_all()  # rows were updated below the ORM: drop stale identity-map state
            # Watermark = highest id with nothing unsettled at or below it.
            # Unsettled = still queued locally or selected-but-unrecorded;
            # the scan frontier itself is settled once both are empty.
            pending_ids = [item.url_id for item in self._queue]
            pending_ids.extend(self._selected)
            watermark = min(pending_ids) - 1 if pending_ids else self._scan_id
            self._persist_state(db, cursor=watermark)
            try:
                db.commit()
            except Exception:
                # Memory moves only after the commit: on failure the outcomes
                # stay buffered (the batch re-runs verbatim on the next flush)
                # and the in-memory watermark stays honest. Roll back so the
                # session is immediately reusable for that retry.
                db.rollback()
                raise
            flushed = len(self._outcomes)
            self._outcomes.clear()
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
            self._round_number = 1
            self._sweep_started_at = None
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
        self._loaded = True

    def _refill(self, db: Session) -> None:
        rows = (
            db.query(GetUrl.id, GetUrl.original_url, ApexDomain.id, GetUrl.topic_score)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                GetUrl.id > self._scan_id,
                GetUrl.is_deleted.is_(False),
                GetUrl.suppression_reason.is_(None),
                ApexDomain.status.not_in(("paused", "banned")),
                (GetUrl.last_attempted_at.is_(None)) | (GetUrl.last_attempted_at < self._sweep_started_at),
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
            # Scan frontier hit the table tail; park it there so the
            # watermark can advance past skipped (already-attempted) rows.
            tail = db.query(GetUrl.id).order_by(GetUrl.id.desc()).limit(1).scalar()
            if tail is not None:
                self._scan_id = max(self._scan_id, int(tail))

    def _rollover(self, db: Session) -> None:
        """Round barrier passed (queue empty, nothing outstanding): flush and
        restart the scan from id 0 with a fresh round timestamp."""

        self.flush(db)
        self._round_number += 1
        self._sweep_started_at = datetime.now(UTC)
        self._round_started_monotonic = time.monotonic()
        self._scan_id = 0
        self._watermark = 0
        self._persist_state(db, cursor=0)
        db.commit()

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


__all__ = ["SweepFrontier", "SweepItem", "SweepOutcome"]
