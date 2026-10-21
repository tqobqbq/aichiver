"""One shared, short-lived read model for operator display counts.

Display counts are scale numbers rendered on the overview and crawl pages.
They are never an input to a decision: commits, job state, plan eligibility,
archive results and review epochs keep reading live facts.  Because nothing
depends on them, one aggregate is computed at most once per TTL window and the
instant it actually ran travels with it, so a page can never present a stale
number as freshly measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import TERMINAL_JOB_STATES
from aichiver.db.models import ApexDomain, GetUrl, GetUrlState, LlmJob, SiteAiPackage
from aichiver.packages.routing import APEX_WAITING, PACKAGE_PROCESSABLE
from aichiver.time import unix_seconds

DISPLAY_COUNTS_TTL_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class DisplayCounts:
    """Operator-facing scale counts and the instant they were measured."""

    computed_at: datetime
    frontier_total: int
    frontier_suppressed: int
    frontier_failed: int
    package_total: int
    active_package_count: int
    updating_package_count: int
    waiting_apex_count: int
    unfinished_job_count: int

    def to_payload(self) -> dict[str, object]:
        return {
            "computed_at": unix_seconds(self.computed_at),
            "frontier": {
                "total": self.frontier_total,
                "eligible": self.frontier_total - self.frontier_suppressed,
                "suppressed": self.frontier_suppressed,
                "failed": self.frontier_failed,
            },
            "site_ai_packages": {
                "total": self.package_total,
                "active": self.active_package_count,
                "updating": self.updating_package_count,
                "waiting_apex": self.waiting_apex_count,
            },
            "llm_jobs": {"unfinished": self.unfinished_job_count},
        }


def _scalar_count(entity: object, *conditions: object):
    return (
        select(func.count()).select_from(entity).where(*conditions).scalar_subquery()
    )


def compute_display_counts(db: Session) -> DisplayCounts:
    """Aggregate every display count in one round trip, without caching."""

    frontier = (
        select(
            func.count(GetUrl.id).label("total"),
            func.count(GetUrlState.url_id)
            .filter(GetUrlState.suppression_reason.is_not(None))
            .label("suppressed"),
            func.count(GetUrlState.url_id)
            .filter(GetUrlState.last_processing_error_kind.is_not(None))
            .label("failed"),
        )
        .select_from(GetUrl)
        .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .subquery()
    )
    row = db.execute(
        select(
            frontier.c.total,
            frontier.c.suppressed,
            frontier.c.failed,
            _scalar_count(SiteAiPackage),
            _scalar_count(SiteAiPackage, PACKAGE_PROCESSABLE),
            _scalar_count(SiteAiPackage, ~PACKAGE_PROCESSABLE),
            _scalar_count(ApexDomain, APEX_WAITING),
            _scalar_count(LlmJob, LlmJob.state.not_in(TERMINAL_JOB_STATES)),
        )
    ).one()
    return DisplayCounts(
        computed_at=datetime.now(UTC),
        frontier_total=int(row[0]),
        frontier_suppressed=int(row[1]),
        frontier_failed=int(row[2]),
        package_total=int(row[3]),
        active_package_count=int(row[4]),
        updating_package_count=int(row[5]),
        waiting_apex_count=int(row[6]),
        unfinished_job_count=int(row[7]),
    )


class DisplayCountsCache:
    """Process-local cache owned by the one serve assembly.

    Expiry runs on the monotonic clock so a wall-clock correction cannot pin a
    stale entry; ``DisplayCounts.computed_at`` stays wall clock because it is
    what the operator reads.
    """

    __slots__ = ("_counts", "_expires_at", "_lock", "_ttl_seconds")

    def __init__(self, *, ttl_seconds: float = DISPLAY_COUNTS_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._lock = Lock()
        self._counts: DisplayCounts | None = None
        self._expires_at = 0.0

    def read(self, db: Session, *, refresh: bool = False) -> DisplayCounts:
        """Return cached counts, or aggregate once when stale or refreshed."""

        with self._lock:
            cached = self._counts
            if not refresh and cached is not None and monotonic() < self._expires_at:
                return cached
            counts = compute_display_counts(db)
            self._counts = counts
            self._expires_at = monotonic() + self._ttl_seconds
            return counts

__all__ = [
    "DISPLAY_COUNTS_TTL_SECONDS",
    "DisplayCounts",
    "DisplayCountsCache",
    "compute_display_counts",
]
