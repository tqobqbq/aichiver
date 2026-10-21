"""The single durable automatic-authoring policy and its pure decision rule."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiAuthoringPolicy

POLICY_ID = 1


@dataclass(frozen=True, slots=True)
class AuthoringPolicy:
    success_weight: int
    failure_weight: int
    thresholds: tuple[int, ...]
    global_notes_auto: bool

    def score(self, *, package_id: int, successes: int, failures: int) -> int:
        """Default-package failures belong to shared repair, not site selection."""
        return successes * self.success_weight + (
            0 if package_id == 0 else failures * self.failure_weight
        )

    def threshold_for(self, automatic_authoring_count: int) -> int | None:
        count = automatic_authoring_count
        return self.thresholds[count] if count < len(self.thresholds) else None

    def should_author(
        self,
        *,
        package_id: int,
        successes: int,
        failures: int,
        automatic_authoring_count: int,
    ) -> bool:
        threshold = self.threshold_for(automatic_authoring_count)
        return threshold is not None and self.score(
            package_id=package_id,
            successes=successes,
            failures=failures,
        ) >= threshold


def parse_thresholds(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(",") if part.strip())


def format_thresholds(values: tuple[int, ...]) -> str:
    return ",".join(str(value) for value in values)


class AuthoringPolicyRepository:
    """Read and update policy without creating jobs or changing apex counters."""

    def read(self, db: Session) -> AuthoringPolicy:
        row = db.get(SiteAiAuthoringPolicy, POLICY_ID)
        if row is None:
            raise RuntimeError("site AI authoring policy row 1 is missing")
        return _from_row(row)

    def update(
        self,
        db: Session,
        *,
        success_weight: int | None = None,
        failure_weight: int | None = None,
        thresholds: tuple[int, ...] | None = None,
        global_notes_auto: bool | None = None,
    ) -> AuthoringPolicy:
        row = db.execute(
            select(SiteAiAuthoringPolicy)
            .where(SiteAiAuthoringPolicy.id == POLICY_ID)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        policy = AuthoringPolicy(
            success_weight=(
                row.success_weight if success_weight is None else success_weight
            ),
            failure_weight=(
                row.failure_weight if failure_weight is None else failure_weight
            ),
            thresholds=parse_thresholds(row.thresholds) if thresholds is None else thresholds,
            global_notes_auto=(
                row.global_notes_auto if global_notes_auto is None else global_notes_auto
            ),
        )
        row.success_weight = policy.success_weight
        row.failure_weight = policy.failure_weight
        row.thresholds = format_thresholds(policy.thresholds)
        row.global_notes_auto = policy.global_notes_auto
        db.flush()
        return policy


def _from_row(row: SiteAiAuthoringPolicy) -> AuthoringPolicy:
    return AuthoringPolicy(
        success_weight=row.success_weight,
        failure_weight=row.failure_weight,
        thresholds=parse_thresholds(row.thresholds),
        global_notes_auto=row.global_notes_auto,
    )


__all__ = [
    "AuthoringPolicy",
    "AuthoringPolicyRepository",
    "POLICY_ID",
    "format_thresholds",
    "parse_thresholds",
]
