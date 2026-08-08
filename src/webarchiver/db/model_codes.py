from __future__ import annotations

from sqlalchemy import Text
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.model_base import Base, BigIntPk, CreatedOnlyMixin


class SchemeCode(CreatedOnlyMixin, Base):
    __tablename__ = "scheme_codes"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True, index=True)


class ContentTypeCode(CreatedOnlyMixin, Base):
    __tablename__ = "content_type_codes"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    # Response Content-Type headers are remote data and can legitimately exceed
    # the request-side 255-character validation bound.
    name: Mapped[str] = mapped_column(Text, unique=True, index=True)
