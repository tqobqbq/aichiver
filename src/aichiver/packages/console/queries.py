"""SQLAlchemy reads for the Site-AI operator console."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import OP_REPAIR, UNFINISHED_JOB_STATES
from aichiver.db.list_search import SearchMode, hostname_predicate, numeric_id
from aichiver.db.models.console import AuthoringWorkflow
from aichiver.db.models.site_ai import ApexDomain, SiteAiPackage
from aichiver.packages.routing import PACKAGE_STATE, PACKAGE_WRITER

RowT = TypeVar("RowT")


@dataclass(frozen=True, slots=True)
class RowPage(Generic[RowT]):
    rows: list[RowT]
    has_more: bool
    next_id: int | None


@dataclass(frozen=True, slots=True)
class PackageRecord:
    row: SiteAiPackage
    current_count: int
    pending_count: int
    state: str
    has_writer: bool


def _package_query(db: Session):
    return db.query(SiteAiPackage, PACKAGE_STATE.label("state"), PACKAGE_WRITER.label("has_writer"))


def _package_records(db: Session, rows) -> list[PackageRecord]:
    if not rows:
        return []
    package_ids = [int(row.id) for row, _state, _writer in rows]
    current_counts = dict(db.query(ApexDomain.site_ai_package_id, func.count(ApexDomain.id)).filter(
        ApexDomain.site_ai_package_id.in_(package_ids),
    ).group_by(ApexDomain.site_ai_package_id).all())
    pending_counts = dict(db.query(AuthoringWorkflow.target_package_id, func.count(AuthoringWorkflow.id)).filter(
        AuthoringWorkflow.target_package_id.in_(package_ids), AuthoringWorkflow.operation != OP_REPAIR,
        AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
    ).group_by(AuthoringWorkflow.target_package_id).all())
    return [
        PackageRecord(
            row=row, state=state, has_writer=writer,
            current_count=current_counts.get(int(row.id), 0),
            pending_count=pending_counts.get(int(row.id), 0),
        )
        for row, state, writer in rows
    ]


def list_package_records(
    db: Session,
    *,
    before_id: int | None,
    limit: int,
    offset: int = 0,
    q: str = "",
    match: SearchMode = "exact",
) -> RowPage[PackageRecord]:
    query = _package_query(db)
    if before_id is not None:
        query = query.filter(SiteAiPackage.id < before_id)
    if q:
        identity = numeric_id(q)
        query = query.filter(
            SiteAiPackage.frontend_registered_name.icontains(q, autoescape=True) if match == "contains"
            else SiteAiPackage.id == identity if identity is not None
            else SiteAiPackage.frontend_registered_name == q
        )
    rows = query.order_by(SiteAiPackage.id.desc()).offset(offset).limit(limit + 1).all()
    page = _package_records(db, rows[:limit])
    has_more = len(rows) > limit
    return RowPage(rows=page, has_more=has_more, next_id=int(page[-1].row.id) if has_more else None)


def package_record(db: Session, package_id: int) -> PackageRecord:
    rows = _package_query(db).filter(SiteAiPackage.id == package_id).all()
    if not rows:
        raise LookupError(f"Site-AI package {package_id} does not exist")
    return _package_records(db, rows)[0]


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
    state: str | None = None,
    offset: int = 0,
    q: str = "",
    match: SearchMode = "exact",
    search_by: str = "job",
) -> RowPage[AuthoringWorkflow]:
    query = db.query(AuthoringWorkflow)
    if state is not None:
        query = query.filter(AuthoringWorkflow.state == state)
    if before_id is not None:
        query = query.filter(AuthoringWorkflow.id < before_id)
    if q:
        identity = numeric_id(q)
        if search_by in {"package", "conversation"}:
            column = AuthoringWorkflow.target_package_id if search_by == "package" else AuthoringWorkflow.conversation_id
            predicate = column == identity if identity is not None else false()
        elif match == "exact" and identity is not None:
            predicate = (AuthoringWorkflow.apex_domain_id if search_by == "apex" else AuthoringWorkflow.id) == identity
        else:
            host = ApexDomain.apex_hostname.icontains(q, autoescape=True) if match == "contains" else hostname_predicate(q)
            predicate = AuthoringWorkflow.apex_domain_id.in_(select(ApexDomain.id).where(host))
        query = query.filter(predicate)
    rows = query.order_by(AuthoringWorkflow.id.desc()).offset(offset).limit(limit + 1).all()
    page = rows[:limit]
    has_more = len(rows) > limit
    return RowPage(rows=page, has_more=has_more, next_id=int(page[-1].id) if has_more else None)


def require_job(db: Session, job_id: int) -> AuthoringWorkflow:
    row = db.get(AuthoringWorkflow, job_id)
    if row is None:
        raise LookupError(f"Site-AI job {job_id} does not exist")
    return row


__all__ = [
    "PackageRecord",
    "RowPage",
    "list_job_rows",
    "list_package_records",
    "package_record",
    "require_job",
    "require_package",
]
