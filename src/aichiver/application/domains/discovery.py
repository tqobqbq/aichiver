"""Bounded, read-only domain and authoring lookup for package discovery."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import OP_REPAIR, ACTIVE_JOB_STATES
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.routing import PACKAGE_STATE


def search_apexes(
    db: Session, *, query: str, limit: int = 20, include_revision: bool = False,
) -> dict[str, object]:
    query = query.strip()
    if not query:
        raise ValueError("query must not be blank")
    apex_job_id = (select(AuthoringWorkflow.id).where(
        AuthoringWorkflow.apex_domain_id == ApexDomain.id, AuthoringWorkflow.operation != OP_REPAIR,
    ).order_by(AuthoringWorkflow.state.in_(ACTIVE_JOB_STATES).desc(), AuthoringWorkflow.id.desc())
        .limit(1).correlate(ApexDomain).scalar_subquery())
    rows = db.execute(
        select(ApexDomain, PACKAGE_STATE.label("package_state"), ApexBlacklistEntry.apex_domain_id,
               apex_job_id.label("authoring_job_id"), SiteAiPackage.current_commit_oid)
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .outerjoin(ApexBlacklistEntry, ApexBlacklistEntry.apex_domain_id == ApexDomain.id)
        .where(ApexDomain.apex_hostname.icontains(query, autoescape=True))
        .order_by((func.lower(ApexDomain.apex_hostname) == query.lower()).desc(),
                  ApexDomain.apex_hostname, ApexDomain.id).limit(limit + 1)
    ).all()
    page = rows[:limit]
    job_ids = {row.authoring_job_id for row in page if row.authoring_job_id is not None}
    package_ids = [row[0].site_ai_package_id for row in page]
    jobs = db.scalars(select(AuthoringWorkflow).where(
        or_(AuthoringWorkflow.id.in_(job_ids),
            AuthoringWorkflow.target_package_id.in_(package_ids) & AuthoringWorkflow.state.in_(ACTIVE_JOB_STATES)),
    )).all() if page else []
    by_apex = {job.apex_domain_id: job for job in jobs if job.id in job_ids}
    by_package = {job.target_package_id: job for job in jobs
                  if job.target_package_id is not None and job.state in ACTIVE_JOB_STATES}
    items = []
    for apex, package_state, blacklisted, _, revision in page:
        job = by_apex.get(apex.id)
        writer = by_package.get(apex.site_ai_package_id)
        items.append({
            "apex_id": apex.id, "apex_hostname": apex.apex_hostname,
            "status": apex.status, "blacklisted": blacklisted is not None,
            "package_id": apex.site_ai_package_id, "package_state": package_state,
            "authoring_job": _job(job), "package_writer": _job(writer),
            **({"commit_oid": revision} if include_revision else {}),
        })
    return {
        "query": query, "items": items, "has_more": len(rows) > limit,
        "package_zero_meaning": "0 is the shared default: no generated site package is currently bound. "
                                "A specialized package may still be in progress; inspect authoring_job.",
    }


def _job(job: AuthoringWorkflow | None) -> dict[str, object] | None:
    return None if job is None else {
        "job_id": job.id, "operation": job.operation, "state": job.state,
        "target_package_id": job.target_package_id, "wait_for_apex_id": job.wait_for_apex_id,
        "unfinished": job.state in ACTIVE_JOB_STATES,
        "resolution": job.resolution,
    }
