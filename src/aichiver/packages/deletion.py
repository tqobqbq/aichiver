"""Delete unreferenced package facts in the caller's short transaction."""

from __future__ import annotations
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session
from aichiver.db.models import ApexDomain, CrawlPlan, LlmJob, SiteAiPackage
from aichiver.authoring.state import UNFINISHED_JOB_STATES, WorkflowConflict, WorkflowNotFound


def delete_package_facts(db: Session, package_id: int) -> tuple[int, ...]:
    if package_id == 0:
        raise WorkflowConflict("Package 0 ships with the deployment and cannot be deleted")
    package = db.scalar(
        select(SiteAiPackage).where(SiteAiPackage.id == package_id).with_for_update()
    )
    if package is None:
        raise WorkflowNotFound(f"Site-AI package {package_id} does not exist")
    apex = db.scalar(
        select(ApexDomain.id)
        .where(
            or_(
                ApexDomain.site_ai_package_id == package_id,
                ApexDomain.pending_site_ai_package_id == package_id,
            )
        )
        .limit(1)
    )
    if apex is not None:
        raise WorkflowConflict(
            "package is referenced by a current or pending apex; rebind it first"
        )
    # Lock disabled plans too: enabling an existing plan does not recheck its
    # unchanged package foreign key and must not race the reference decision.
    plans = db.scalars(
        select(CrawlPlan)
        .where(CrawlPlan.site_ai_package_id == package_id)
        .order_by(CrawlPlan.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if any(plan.enabled for plan in plans):
        raise WorkflowConflict("package has an enabled plan; disable it first")
    unfinished = db.scalar(
        select(LlmJob.id)
        .where(
            LlmJob.target_package_id == package_id,
            LlmJob.state.in_(UNFINISHED_JOB_STATES),
        )
        .limit(1)
    )
    if unfinished is not None:
        raise WorkflowConflict(
            "package has an unfinished authoring job; finish it first"
        )
    job_ids = tuple(
        db.scalars(select(LlmJob.id).where(LlmJob.target_package_id == package_id))
    )
    db.execute(delete(LlmJob).where(LlmJob.target_package_id == package_id))
    db.delete(package)
    db.flush()
    return job_ids
