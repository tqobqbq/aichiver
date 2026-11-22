"""Delete unreferenced package facts in the caller's short transaction."""

from __future__ import annotations
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from aichiver.db.models import ApexDomain, CrawlPlan, LlmConversation, LlmConversationMessage, AuthoringWorkflow, SiteAiPackage
from aichiver.authoring.state import UNFINISHED_JOB_STATES, WorkflowConflict, WorkflowNotFound


def delete_package_facts(db: Session, package_id: int) -> tuple[int, ...]:
    if package_id == 0:
        raise WorkflowConflict("The default package 0 cannot be deleted")
    package = db.scalar(
        select(SiteAiPackage).where(SiteAiPackage.id == package_id).with_for_update()
    )
    if package is None:
        raise WorkflowNotFound(f"Site-AI package {package_id} does not exist")
    apex = db.scalar(
        select(ApexDomain.id)
        .where(ApexDomain.site_ai_package_id == package_id)
        .limit(1)
    )
    if apex is not None:
        raise WorkflowConflict(
            "package is referenced by a current apex; rebind it first"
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
        select(AuthoringWorkflow.id)
        .where(
            AuthoringWorkflow.target_package_id == package_id,
            AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
        )
        .limit(1)
    )
    if unfinished is not None:
        raise WorkflowConflict(
            "package has an unfinished authoring job; finish it first"
        )
    job_ids = tuple(
        db.scalars(select(AuthoringWorkflow.id).where(AuthoringWorkflow.target_package_id == package_id))
    )
    conversation_ids = tuple(db.scalars(select(AuthoringWorkflow.conversation_id).where(
        AuthoringWorkflow.target_package_id == package_id,
    ).distinct()))
    db.execute(delete(LlmConversationMessage).where(LlmConversationMessage.job_id.in_(job_ids)))
    # Keep the tiny terminal LLM ledger: deleting IDs above the completed prefix
    # would turn its next-position test into a gap. No unfinished workflow survives here.
    db.execute(delete(AuthoringWorkflow).where(AuthoringWorkflow.target_package_id == package_id))
    db.execute(delete(LlmConversation).where(
        LlmConversation.id.in_(conversation_ids),
        ~select(AuthoringWorkflow.id).where(AuthoringWorkflow.conversation_id == LlmConversation.id).exists(),
    ))
    db.delete(package)
    db.flush()
    return job_ids
