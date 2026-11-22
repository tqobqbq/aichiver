from __future__ import annotations

from sqlalchemy import ForeignKey, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.models.base import Base, SignedInt16, SignedInt32


class SiteAccount(Base):
    """Numbered accounts within an apex, shared across package versions."""

    __tablename__ = "site_accounts"

    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32, ForeignKey("apex_domains.id"), primary_key=True,
        autoincrement=False,
    )
    account_id: Mapped[int] = mapped_column(
        SignedInt16, primary_key=True, autoincrement=False,
    )
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    password: Mapped[str | None] = mapped_column(Text, nullable=True)
    cookies: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb"), nullable=False,
    )
