"""Append-only Content-Type identities shared by captures and POST URLs."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.concurrency import add_or_get_on_conflict
from aichiver.db.models import ContentTypeCode


def content_type_code(db: Session, name: str) -> int:
    """Return the id of one canonical Content-Type name, creating it once."""

    def lookup() -> ContentTypeCode | None:
        return db.scalars(select(ContentTypeCode).where(ContentTypeCode.name == name)).one_or_none()

    return (lookup() or add_or_get_on_conflict(db, ContentTypeCode(name=name), lookup)).id


__all__ = ["content_type_code"]
