"""Per-apex quota policy, changed in the caller's transaction."""
from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from aichiver.capture.request_cost import DOCUMENT_REQUEST_COST, OTHER_REQUEST_COST
from aichiver.db.models import ApexRateLimitPolicy, ApexRateLimitWindow
from aichiver.url_identity import extract_apex_domain


def normalize_windows(windows) -> tuple[tuple[int, int], ...]:
    """Use the same cost units and window shape for settings and SDK policies."""
    values = tuple(tuple(pair) for pair in windows)
    if (
        not 1 <= len(values) <= 16
        or any(len(pair) != 2 or any(type(v) is not int for v in pair) for pair in values)
        or len({pair[0] for pair in values}) != len(values)
        or any(not 1 <= duration < 2**31 or not DOCUMENT_REQUEST_COST <= capacity < 2**31
               for duration, capacity in values)
    ):
        raise ValueError(
            "rate-limit windows need 1..16 unique positive durations, "
            f"each with a capacity of at least {DOCUMENT_REQUEST_COST}"
        )
    return tuple(sorted(values))


class DirectRateLimits:
    """Policy changes commit/roll back with lifecycle or another package call.

    Admission runs in a separate short transaction, so new settings become
    effective after this call commits. Existing counters are never cleared.
    """

    def __init__(self, session: Session, defaults: tuple[tuple[int, int], ...] | None):
        self.session = session
        self.defaults = defaults

    def get(self, apex_hostname: str) -> dict:
        """Return source, windows (capacity/used_cost/remaining_cost/resets_in_seconds), and request_costs."""
        if self.defaults is None:
            raise RuntimeError("HTTP quota backend is unavailable")
        apex = extract_apex_domain(f"https://{apex_hostname}/")
        self.session.flush()
        override = self.session.scalar(select(ApexRateLimitPolicy.windows).where(ApexRateLimitPolicy.apex_hostname == apex))
        windows = self.defaults if override is None else override
        now = self.session.scalar(select(func.clock_timestamp()))
        usage = {row.duration_seconds: row for row in self.session.execute(
            select(ApexRateLimitWindow.duration_seconds, ApexRateLimitWindow.window_ends_at, ApexRateLimitWindow.used_cost)
            .where(ApexRateLimitWindow.apex_hostname == apex)
        )}
        result = []
        for duration, capacity in windows:
            row = usage.get(duration)
            active = row is not None and row.window_ends_at > now
            used = row.used_cost if active else 0
            result.append({"duration_seconds": duration, "capacity": capacity, "used_cost": used,
                           "remaining_cost": max(0, capacity - used),
                           "resets_in_seconds": max(0.0, (row.window_ends_at - now).total_seconds()) if active else 0.0})
        return {"apex_hostname": apex, "source": "default" if override is None else "override", "windows": result,
                "request_costs": {"document_or_extensionless": DOCUMENT_REQUEST_COST, "known_asset_extension": OTHER_REQUEST_COST}}

    def set(self, apex_hostname: str, windows: Sequence[tuple[int, int]] | None) -> dict:
        """Set [(duration_seconds, capacity_in_cost_units), ...]; None restores defaults.

        Example: http.set_rate_limit('example.org', [(60, 100)]) permits ten
        document requests per minute (document cost 10, known asset cost 1).
        Use 1..16 unique positive durations and capacities >= 10, else ValueError.
        Returns get_rate_limit's policy/usage view. Changes apply after this call
        commits; current counters persist. RuntimeError if quota is unavailable.
        """
        if self.defaults is None:
            raise RuntimeError("HTTP quota backend is unavailable")
        apex = extract_apex_domain(f"https://{apex_hostname}/")
        table = ApexRateLimitPolicy
        if windows is None:
            self.session.execute(delete(table).where(table.apex_hostname == apex))
        else:
            statement = insert(table).values(apex_hostname=apex, windows=normalize_windows(windows))
            self.session.execute(statement.on_conflict_do_update(
                index_elements=[table.apex_hostname], set_={"windows": statement.excluded.windows},
                where=table.windows != statement.excluded.windows,
            ))
        return self.get(apex)
