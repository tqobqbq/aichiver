"""SQLAlchemy reads for the Site-AI operator console."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import OP_REPAIR, UNFINISHED_JOB_STATES
from aichiver.packages.routing import PACKAGE_STATE, PACKAGE_WRITER, package_state
from aichiver.db.models.console import LlmJob
from aichiver.db.models.site_ai import ApexDomain, SiteAiPackage


RowT = TypeVar("RowT")


@dataclass(frozen=True, slots=True)
class RowPage(Generic[RowT]):
    rows: list[RowT]
    has_more: bool


@dataclass(frozen=True, slots=True)
class PackageRecord:
    row: SiteAiPackage
    current_count: int
    pending_count: int
    state: str
    has_writer: bool


def list_package_records(
    db: Session,
    *,
    status: str | None,
    before_id: int | None,
    limit: int,
) -> RowPage[PackageRecord]:
    query = db.query(SiteAiPackage, PACKAGE_STATE.label("state"), PACKAGE_WRITER.label("has_writer"))
    if status is not None:
        query = query.filter(PACKAGE_STATE == status)
    if before_id is not None:
        query = query.filter(SiteAiPackage.id < before_id)
    rows = query.order_by(SiteAiPackage.id.desc()).limit(limit + 1).all()
    page = rows[:limit]
    package_ids = [int(row.id) for row, _state, _writer in page]
    current_counts = _binding_counts(
        db,
        ApexDomain.site_ai_package_id,
        package_ids,
    )
    pending_counts = dict(db.query(LlmJob.target_package_id, func.count(LlmJob.id)).filter(
        LlmJob.target_package_id.in_(package_ids), LlmJob.operation != OP_REPAIR,
        LlmJob.state.in_(UNFINISHED_JOB_STATES),
    ).group_by(LlmJob.target_package_id).all())
    return RowPage(
        rows=[
            PackageRecord(
                row=row, state=state, has_writer=writer,
                current_count=current_counts.get(int(row.id), 0),
                pending_count=pending_counts.get(int(row.id), 0),
            )
            for row, state, writer in page
        ],
        has_more=len(rows) > limit,
    )


def package_record(db: Session, package_id: int) -> PackageRecord:
    row = require_package(db, package_id)
    return PackageRecord(
        row=row, state=package_state(db, package_id),
        has_writer=bool(db.scalar(select(PACKAGE_WRITER).where(SiteAiPackage.id == package_id))),
        current_count=(
            db.query(ApexDomain)
            .filter(ApexDomain.site_ai_package_id == package_id)
            .count()
        ),
        pending_count=(
            db.query(LlmJob)
            .filter(LlmJob.target_package_id == package_id, LlmJob.operation != OP_REPAIR,
                    LlmJob.state.in_(UNFINISHED_JOB_STATES))
            .count()
        ),
    )


def require_package(db: Session, package_id: int) -> SiteAiPackage:
    row = db.get(SiteAiPackage, package_id)
    if row is None:
        raise LookupError(f"Site-AI package {package_id} does not exist")
    return row


def list_job_rows(
    db: Session,
    *,
    before_id: int | None,
    limit: int,
) -> RowPage[LlmJob]:
    query = db.query(LlmJob)
    if before_id is not None:
        query = query.filter(LlmJob.id < before_id)
    rows = query.order_by(LlmJob.id.desc()).limit(limit + 1).all()
    return RowPage(rows=rows[:limit], has_more=len(rows) > limit)


def require_job(db: Session, job_id: int) -> LlmJob:
    row = db.get(LlmJob, job_id)
    if row is None:
        raise LookupError(f"Site-AI job {job_id} does not exist")
    return row


def _binding_counts(
    db: Session,
    package_column: object,
    package_ids: list[int],
) -> dict[int, int]:
    if not package_ids:
        return {}
    rows = (
        db.query(package_column, func.count(ApexDomain.id))
        .filter(package_column.in_(package_ids))
        .group_by(package_column)
        .all()
    )
    return {
        int(package_id): int(count)
        for package_id, count in rows
        if package_id is not None
    }


__all__ = [
    "PackageRecord",
    "RowPage",
    "list_job_rows",
    "list_package_records",
    "package_record",
    "require_job",
    "require_package",
]
