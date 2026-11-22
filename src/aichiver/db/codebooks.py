"""Append-only Content-Type identities shared by captures and POST URLs."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.orm import Session

from aichiver.db.models import ContentTypeCode


def content_type_code(db: Session, name: str) -> int:
    """Return the id of one canonical Content-Type name, creating it once."""

    by_name = select(ContentTypeCode.id).where(ContentTypeCode.name == name)
    code = db.scalar(by_name)
    if code is None:
        code = db.scalar(
            postgresql_insert(ContentTypeCode)
            .values(name=name)
            .on_conflict_do_nothing(constraint="uq_content_type_codes_name")
            .returning(ContentTypeCode.id)
        )
    return db.scalars(by_name).one() if code is None else code


__all__ = ["content_type_code"]
