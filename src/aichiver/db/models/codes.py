from __future__ import annotations

from sqlalchemy import Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.models.base import Base, SignedInt16


class ContentTypeCode(Base):
    __tablename__ = "content_type_codes"
    __table_args__ = (
        UniqueConstraint("name", name="uq_content_type_codes_name"),
    )

    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True)
    # Response Content-Type headers are remote data and can legitimately exceed
    # the request-side 255-character validation bound.
    name: Mapped[str] = mapped_column(Text(collation="C"), nullable=False)
