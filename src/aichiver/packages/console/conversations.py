"""Conversation projections over existing jobs and their original audit files."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from aichiver.authoring.conversations import ConversationAudit
from aichiver.authoring.state import OP_SELECT, STATE_AWAITING_REVIEW, TERMINAL_JOB_STATES, UNFINISHED_JOB_STATES
from aichiver.db.apex_identity import apex_hostnames
from aichiver.db.models import ApexDomain, LlmConversation, LlmConversationMessage, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.console.queries import RowPage

if TYPE_CHECKING:
    from aichiver.packages.console.service import SiteAiConsoleService


_CURRENT_SCENE = case(
    (AuthoringWorkflow.operation == OP_SELECT, "discovery"),
    (AuthoringWorkflow.state == STATE_AWAITING_REVIEW, "review"),
    else_=AuthoringWorkflow.generation_scene,
)


def require_conversation(db: Session, conversation_id: int) -> LlmConversation:
    conversation = db.get(LlmConversation, conversation_id)
    if conversation is None:
        raise LookupError(f"conversation {conversation_id} does not exist")
    return conversation


def conversation_job_ids(db: Session, conversation_id: int) -> list[int]:
    require_conversation(db, conversation_id)
    return list(db.scalars(select(AuthoringWorkflow.id).where(
        AuthoringWorkflow.conversation_id == conversation_id,
    ).order_by(AuthoringWorkflow.id)))


def _message(row: LlmConversationMessage) -> dict[str, object]:
    return {"id": row.id, "job_id": row.job_id, "content": row.content, "created_at": row.created_at.isoformat()}


def conversation_messages(
    db: Session, conversation_id: int, *, before_id: int | None = None, limit: int = 50,
) -> RowPage[dict[str, object]]:
    require_conversation(db, conversation_id)
    query = select(LlmConversationMessage).where(LlmConversationMessage.conversation_id == conversation_id)
    if before_id is not None:
        query = query.where(LlmConversationMessage.id < before_id)
    rows = list(db.scalars(query.order_by(LlmConversationMessage.id.desc()).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return RowPage(rows=[_message(row) for row in reversed(rows)], has_more=more, next_id=rows[-1].id if more else None)


def _summary(
    conversation: LlmConversation, job: AuthoringWorkflow, apex_hostname: str | None,
    latest_message: LlmConversationMessage | None, sessions: list[dict[str, object]],
) -> dict[str, object]:
    latest_session = sessions[-1] if sessions else None
    preview = job.resolution or (latest_message.content if latest_message else "")
    if latest_session:
        preview = latest_session["reason"] or preview
    timestamps = [conversation.created_at.isoformat()]
    if latest_message:
        timestamps.append(latest_message.created_at.isoformat())
    timestamps.extend(session["updated_at"] for session in sessions)
    return {
        "conversation_id": conversation.id, "title": conversation.title,
        "package_id": job.target_package_id, "apex_hostname": apex_hostname,
        "source": conversation.source, "state": str(job.state),
        "scene": "discovery" if job.operation == OP_SELECT else "review" if job.state == STATE_AWAITING_REVIEW else job.generation_scene,
        "updated_at": max(timestamps, key=datetime.fromisoformat),
        "provider": latest_session["provider"] if latest_session else None,
        "model": latest_session["model"] if latest_session else None,
        "preview": preview[:320],
    }


def list_conversations(
    db: Session, service: SiteAiConsoleService, *, before_id: int | None, limit: int,
    package_id: int | None = None, state: str | None = None, scene: str | None = None,
) -> RowPage[dict[str, object]]:
    latest = select(AuthoringWorkflow.conversation_id, func.max(AuthoringWorkflow.id).label("job_id")).group_by(AuthoringWorkflow.conversation_id).subquery()
    message_id = select(func.max(LlmConversationMessage.id)).where(
        LlmConversationMessage.conversation_id == LlmConversation.id,
    ).correlate(LlmConversation).scalar_subquery()
    query = (
        select(LlmConversation, AuthoringWorkflow, ApexDomain.apex_hostname, LlmConversationMessage)
        .select_from(LlmConversation)
        .join(latest, latest.c.conversation_id == LlmConversation.id)
        .join(AuthoringWorkflow, AuthoringWorkflow.id == latest.c.job_id)
        .outerjoin(ApexDomain, ApexDomain.id == AuthoringWorkflow.apex_domain_id)
        .outerjoin(LlmConversationMessage, LlmConversationMessage.id == message_id)
    )
    if before_id is not None:
        query = query.where(AuthoringWorkflow.id < before_id)
    if package_id is not None:
        query = query.where(AuthoringWorkflow.target_package_id == package_id)
    if state is not None:
        query = query.where(AuthoringWorkflow.state == state)
    if scene is not None:
        query = query.where(_CURRENT_SCENE == scene)
    rows = db.execute(query.order_by(AuthoringWorkflow.id.desc()).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    audit = ConversationAudit(service.audit_root)
    sessions = defaultdict(list)
    for session in audit.sessions((job.id for _, job, _, _ in rows), details=False):
        sessions[session["job_id"]].append(session)
    return RowPage(
        rows=[_summary(conversation, job, apex, message, sessions[job.id]) for conversation, job, apex, message in rows],
        has_more=more, next_id=rows[-1][1].id if more else None,
    )


def _job_payloads(db: Session, service: SiteAiConsoleService, rows: Iterable[AuthoringWorkflow]) -> list[dict[str, object]]:
    rows = list(rows)
    names = apex_hostnames(db, (entry["apex_domain_id"] for row in rows for entry in row.apex_bindings or ()))
    policy = service.workflow.execution_policy() if any(row.state == STATE_AWAITING_REVIEW for row in rows) else None
    return [service._job_payload(row, apex_names=names, policy=policy, detail=True) for row in rows]


def conversation_detail(db: Session, service: SiteAiConsoleService, conversation_id: int) -> dict[str, object]:
    conversation = require_conversation(db, conversation_id)
    jobs = list(db.scalars(select(AuthoringWorkflow).where(
        AuthoringWorkflow.conversation_id == conversation_id,
    ).order_by(AuthoringWorkflow.id)))
    if not jobs:
        raise LookupError("conversation has no execution")
    latest = jobs[-1]
    audit = ConversationAudit(service.audit_root)
    sessions = audit.sessions(job.id for job in jobs)
    payloads = _job_payloads(db, service, jobs)
    can_send, reason = True, None
    package = db.get(SiteAiPackage, latest.target_package_id) if latest.target_package_id is not None else None
    writer = db.scalar(select(AuthoringWorkflow).where(
        AuthoringWorkflow.target_package_id == latest.target_package_id,
        AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
    )) if latest.target_package_id is not None else None
    if latest.state not in TERMINAL_JOB_STATES:
        can_send = "modify" in payloads[-1]["allowed_actions"]
        if not can_send:
            reason = "当前任务尚未结束，请等待后继续对话。"
    elif writer is not None:
        can_send, reason = False, f"Package 正由任务 #{writer.id} 处理，请等待该任务结束。"
    if package is None:
        can_send, reason = False, "尚无可继续操作的 package，请通过站点选包入口开始。"
    elif package.id != 0 and package.current_commit_oid is None and latest.state in TERMINAL_JOB_STATES:
        can_send, reason = False, "Package 尚无已发布源码，请先完成原生成任务。"
    waiting = []
    if latest.target_package_id is not None and latest.state not in TERMINAL_JOB_STATES:
        waiting = [run for run in service.workflow.package_runtime.status_snapshot()["runs"] if run["package_id"] == latest.target_package_id]
    message = db.scalar(select(LlmConversationMessage).where(
        LlmConversationMessage.conversation_id == conversation_id,
    ).order_by(LlmConversationMessage.id.desc()).limit(1))
    apex = db.get(ApexDomain, latest.apex_domain_id) if latest.apex_domain_id is not None else None
    summary = _summary(conversation, latest, apex.apex_hostname if apex else None, message, sessions)
    for session in sessions:
        del session["reason"]
    return {
        **summary,
        "jobs": payloads, "sessions": sessions,
        "can_send": can_send, "busy_reason": reason, "waiting_calls": waiting,
    }


__all__ = ["conversation_detail", "conversation_job_ids", "conversation_messages", "list_conversations", "require_conversation"]
