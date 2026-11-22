"""One shared, short-lived read model for operator display counts.

URL scale comes from PostgreSQL's last table-size estimate; unavailable
statistics remain unknown. Small control tables retain exact counts. None of
these display values participates in scheduling or other business decisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import TERMINAL_JOB_STATES
from aichiver.db.models import ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.routing import APEX_WAITING, PACKAGE_STATE
from aichiver.time import unix_seconds

DISPLAY_COUNTS_TTL_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class DisplayCounts:
    """Operator-facing scale counts and the instant they were read."""

    computed_at: datetime
    frontier_estimated_total: int | None
    package_total: int
    ready_package_count: int
    waiting_package_count: int
    modifying_package_count: int
    unavailable_package_count: int
    waiting_apex_count: int
    unfinished_job_count: int

    def to_payload(self) -> dict[str, object]:
        return {
            "computed_at": unix_seconds(self.computed_at),
            "frontier": {
                "estimated_total": self.frontier_estimated_total,
            },
            "site_ai_packages": {
                "total": self.package_total,
                "ready": self.ready_package_count,
                "waiting": self.waiting_package_count,
                "modifying": self.modifying_package_count,
                "unavailable": self.unavailable_package_count,
                "waiting_apex": self.waiting_apex_count,
            },
            "authoring_workflows": {"unfinished": self.unfinished_job_count},
        }


def _scalar_count(entity: object, *conditions: object):
    return (
        select(func.count()).select_from(entity).where(*conditions).scalar_subquery()
    )


def compute_display_counts(db: Session) -> DisplayCounts:
    """Read display counts in one round trip without scanning URL/Capture tables."""

    frontier_estimate = literal_column(
        "(SELECT CASE WHEN reltuples >= 0 THEN reltuples::bigint END "
        "FROM pg_catalog.pg_class WHERE oid = 'get_urls'::regclass)"
    )
    states = select(PACKAGE_STATE.label("state")).select_from(SiteAiPackage).subquery()
    packages = (
        select(
            func.count().label("total"),
            *(func.count().filter(states.c.state == state).label(state)
              for state in ("ready", "waiting", "modifying", "unavailable")),
        )
        .select_from(states)
        .subquery()
    )
    row = db.execute(
        select(
            frontier_estimate,
            packages.c.total,
            packages.c.ready,
            packages.c.waiting,
            packages.c.modifying,
            packages.c.unavailable,
            _scalar_count(ApexDomain, APEX_WAITING),
            _scalar_count(AuthoringWorkflow, AuthoringWorkflow.state.not_in(TERMINAL_JOB_STATES)),
        ).select_from(packages)
    ).one()
    return DisplayCounts(
        computed_at=datetime.now(UTC),
        frontier_estimated_total=None if row[0] is None else int(row[0]),
        package_total=int(row[1]),
        ready_package_count=int(row[2]),
        waiting_package_count=int(row[3]),
        modifying_package_count=int(row[4]),
        unavailable_package_count=int(row[5]),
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
