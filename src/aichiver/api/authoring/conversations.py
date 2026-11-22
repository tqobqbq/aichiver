"""Browse all script conversations and incrementally read their original audit."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.pagination import cursor_int, decode_cursor, encode_cursor
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import Instruction, JobId, RequestPackageId, SourceContentLimit, SourceOffset
from aichiver.authoring.conversations import ConversationAudit
from aichiver.authoring.execution_policy import Scene
from aichiver.db.enums import LlmState
from aichiver.packages.console.conversations import conversation_detail, conversation_job_ids, conversation_messages, list_conversations
from aichiver.packages.console.service import SiteAiConsoleService

router = APIRouter()


class NewConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    package_id: RequestPackageId
    instruction: Instruction


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: Instruction
    expected_job_id: int = Field(strict=True)
    expected_candidate_commit_oid: str | None = Field(default=None, min_length=1, max_length=64)
    expected_review_epoch: int | None = Field(default=None, strict=True, gt=0)


@router.post("/conversations", status_code=202)
def start_conversation(
    request: NewConversation,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.start_conversation(db, package_id=request.package_id, instruction=request.instruction)


@router.post("/conversations/{conversation_id}/messages", status_code=202)
def send_message(
    conversation_id: JobId,
    request: SendMessage,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        return service.send_message(
            db, conversation_id=conversation_id, instruction=request.instruction,
            expected_job_id=request.expected_job_id,
            expected_commit_oid=request.expected_candidate_commit_oid,
            expected_review_epoch=request.expected_review_epoch,
        )


@router.get("/conversations")
def conversations(
    cursor: str | None = None,
    package_id: int | None = None,
    state: LlmState | None = None,
    scene: Scene | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    filters = {"package_id": package_id, "state": state, "scene": scene}
    with console_errors():
        before = cursor_int(decode_cursor(cursor, "site-ai-conversations", filters=filters), "job_id", minimum=None) if cursor else None
        page = list_conversations(db, service, before_id=before, limit=limit, **filters)
    return {
        "items": page.rows, "has_more": page.has_more,
        "next_cursor": encode_cursor("site-ai-conversations", {"job_id": page.next_id}, filters=filters) if page.next_id is not None else None,
    }


@router.get("/conversations/{conversation_id}")
def detail(
    conversation_id: JobId,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        result = conversation_detail(db, service, conversation_id)
        messages = _message_page(conversation_messages(db, conversation_id), conversation_id)
        return {**result, "messages": messages["items"], "messages_has_more": messages["has_more"], "messages_next_cursor": messages["next_cursor"]}


def _message_page(page, conversation_id: int) -> dict[str, object]:
    return {
        "items": page.rows, "has_more": page.has_more,
        "next_cursor": encode_cursor("conversation-messages", {"message_id": page.next_id}, filters={"conversation_id": conversation_id}) if page.next_id is not None else None,
    }


@router.get("/conversations/{conversation_id}/messages")
def messages(
    conversation_id: JobId,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    with console_errors():
        before = cursor_int(decode_cursor(cursor, "conversation-messages", filters={"conversation_id": conversation_id}), "message_id", minimum=None) if cursor else None
        return _message_page(conversation_messages(db, conversation_id, before_id=before, limit=limit), conversation_id)


@router.get("/conversations/{conversation_id}/sessions/{session_id}/events")
def events(
    conversation_id: JobId,
    session_id: str,
    offset: SourceOffset = 0,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        ids = conversation_job_ids(db, conversation_id)
        return ConversationAudit(service.audit_root).events(session_id, ids, offset=offset, limit=limit)


@router.get("/conversations/{conversation_id}/sessions/{session_id}/files/{name}")
def audit_file(
    conversation_id: JobId,
    session_id: str,
    name: str,
    offset: SourceOffset = 0,
    limit: SourceContentLimit = 65_536,
    db: Session = Depends(db_session),
    service: SiteAiConsoleService = Depends(console_service),
) -> dict[str, object]:
    with console_errors():
        ids = conversation_job_ids(db, conversation_id)
        return ConversationAudit(service.audit_root).file(session_id, ids, name, offset=offset, limit=limit)


__all__ = ["router"]
