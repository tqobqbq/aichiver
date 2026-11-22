"""Construct authoring fixtures with their real conversation ownership."""

from sqlalchemy.orm import Session

from aichiver.db.models import LlmConversation, AuthoringWorkflow


def job_with_conversation(db: Session, **values: object) -> AuthoringWorkflow:
    conversation = LlmConversation(title="Test workflow", source="manual")
    db.add(conversation)
    db.flush()
    return AuthoringWorkflow(conversation_id=conversation.id, **values)
